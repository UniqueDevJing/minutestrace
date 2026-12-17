"""ASR provider interface (stage 3).

One runnable default: the existing DashScope/Paraformer cloud ASR, moved
behind :class:`AsrProvider` unchanged in behaviour (async submit/poll,
allowlisted result URL, AiCallLog accounting) and extended to carry
word-level timestamps and provider confidence when the provider returns
them.

FunASR / WhisperX are optional local adapters.  They are skeletons only:
``verified = False`` and ``transcribe`` fails closed with an explicit
"未实测" error instead of pretending to work.  Wiring a real local model
means implementing ``transcribe`` against a deployed FunASR/WhisperX
runtime and flipping ``verified`` after an end-to-end check; the segment
shape below is the contract they must return.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import AiCallLog, AiModelConfig, MeetingAsset
from .url_policy import validate_provider_url


class AsrProviderUnavailable(RuntimeError):
    """Provider selected but not usable (unverified skeleton / missing runtime)."""


def _word_list(sentence: dict[str, Any], offset_ms: int) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for word in sentence.get("words") or []:
        if not isinstance(word, dict):
            continue
        text = str(word.get("text") or word.get("word") or "").strip()
        start = word.get("begin_time", word.get("start_ms", word.get("start")))
        end = word.get("end_time", word.get("end_ms", word.get("end")))
        if not text or start is None or end is None:
            continue
        item: dict[str, Any] = {
            "text": text,
            "start_ms": int(start) + offset_ms,
            "end_ms": int(end) + offset_ms,
        }
        confidence = word.get("confidence")
        if isinstance(confidence, (int, float)):
            item["confidence"] = max(0.0, min(1.0, float(confidence)))
        words.append(item)
    return words


def _segment_confidence(sentence: dict[str, Any], words: list[dict[str, Any]]) -> float | None:
    """Provider confidence only; unknown stays None, never estimated."""
    confidence = sentence.get("confidence")
    if isinstance(confidence, (int, float)):
        return max(0.0, min(1.0, float(confidence)))
    word_scores = [word["confidence"] for word in words if "confidence" in word]
    if word_scores and len(word_scores) == len(words):
        return round(sum(word_scores) / len(word_scores), 4)
    return None


def normalize_sentence(sentence: dict[str, Any], offset_ms: int = 0) -> dict[str, Any]:
    words = _word_list(sentence, offset_ms)
    return {
        "start_ms": int(sentence.get("begin_time") or 0) + offset_ms,
        "end_ms": int(sentence.get("end_time") or 0) + offset_ms,
        "speaker_label": f"speaker-{sentence.get('speaker_id', 0)}",
        "speaker_name": None,
        "text": str(sentence.get("text") or "").strip(),
        "words": words,
        "confidence": _segment_confidence(sentence, words),
    }


class AsrProvider(Protocol):
    name: str
    verified: bool

    def transcribe(
        self, db: Session, asset: MeetingAsset, offset_ms: int = 0,
        asset_url: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return segments: start_ms/end_ms/speaker_label/speaker_name/text
        plus ``words`` (word timestamps, possibly empty) and ``confidence``
        (float in [0,1] or None when the provider does not report it)."""
        ...


class DashScopeAsrProvider:
    """Existing cloud ASR (Paraformer via DashScope), the verified default."""

    name = "dashscope"
    verified = True

    def transcribe(
        self, db: Session, asset: MeetingAsset, offset_ms: int = 0,
        asset_url: str | None = None,
    ) -> list[dict[str, Any]]:
        settings = get_settings()
        model_config = db.scalar(select(AiModelConfig).where(AiModelConfig.purpose == "transcription"))
        if model_config and not model_config.enabled:
            raise RuntimeError("转写模型已停用")
        asr_model = model_config.model if model_config else settings.asr_model
        asr_base_url = model_config.base_url if model_config else settings.asr_base_url
        started = time.perf_counter()
        success = False
        error = ""
        if not settings.llm_api_key:
            error = "服务器尚未配置百炼 API Key，文本资料仍可直接导入"
            raise RuntimeError(error)
        if not asset_url:
            raise RuntimeError("云 ASR 需要可访问的资料 URL")
        try:
            validate_provider_url(
                asr_base_url,
                settings.provider_allowed_hosts,
                allow_insecure_local=settings.environment.lower() in {"development", "test"},
            )
            submit = httpx.post(
                f"{asr_base_url.rstrip('/')}/services/audio/asr/transcription",
                follow_redirects=False,
                headers={"Authorization": f"Bearer {settings.llm_api_key}", "X-DashScope-Async": "enable"},
                json={
                    "model": asr_model,
                    "input": {"file_urls": [asset_url]},
                    "parameters": {"channel_id": [0], "diarization_enabled": True, "language_hints": ["zh", "en"]},
                },
                timeout=30,
            )
            submit.raise_for_status()
            task_id = submit.json()["output"]["task_id"]
            deadline = time.time() + 1800
            while time.time() < deadline:
                response = httpx.get(
                    f"{asr_base_url.rstrip('/')}/tasks/{task_id}",
                    follow_redirects=False,
                    headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                    timeout=30,
                )
                response.raise_for_status()
                body = response.json()
                status = body.get("output", {}).get("task_status")
                if status == "SUCCEEDED":
                    result_url = body["output"]["results"][0]["transcription_url"]
                    # The result URL comes from the provider response; treat
                    # it as untrusted input and apply the same allowlist.
                    validate_provider_url(
                        result_url,
                        settings.provider_allowed_hosts,
                        allow_insecure_local=settings.environment.lower() in {"development", "test"},
                    )
                    transcript = httpx.get(result_url, timeout=60, follow_redirects=False).json()
                    sentences = (transcript.get("transcripts") or [{}])[0].get("sentences") or []
                    success = True
                    return [
                        normalize_sentence(sentence, offset_ms)
                        for sentence in sentences
                        if sentence.get("text")
                    ]
                if status in {"FAILED", "CANCELED", "UNKNOWN"}:
                    raise RuntimeError(body.get("output", {}).get("message") or f"转写任务失败：{status}")
                time.sleep(5)
            raise TimeoutError("转写任务超过 30 分钟")
        except Exception as exc:
            error = str(exc)[:500]
            raise
        finally:
            db.add(
                AiCallLog(
                    meeting_id=asset.meeting_id,
                    purpose="transcription",
                    model=asr_model,
                    success=success,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    error=error,
                )
            )
            db.commit()


class _UnverifiedLocalProvider:
    """Skeleton for a local ASR runtime.  未实测: not wired to any deployment.

    Selecting it fails closed with guidance instead of silently falling
    back to the cloud provider (which would send audio off-box against
    the operator's explicit choice).
    """

    name = "unverified"
    verified = False
    runtime_hint = ""

    def transcribe(
        self, db: Session, asset: MeetingAsset, offset_ms: int = 0,
        asset_url: str | None = None,
    ) -> list[dict[str, Any]]:
        raise AsrProviderUnavailable(
            f"ASR Provider {self.name} 为可选适配器骨架，未实测、未接入真实部署；"
            f"{self.runtime_hint}在完成端到端验证前请使用默认 dashscope。"
        )


class FunAsrProvider(_UnverifiedLocalProvider):
    name = "funasr"
    runtime_hint = "需部署 FunASR（如 paraformer-zh + cam++ 说话人分离）并实现 transcribe 返回词级时间戳；"


class WhisperXProvider(_UnverifiedLocalProvider):
    name = "whisperx"
    runtime_hint = "需部署 WhisperX（Whisper + wav2vec2 对齐 + pyannote 分离）并实现 transcribe 返回词级时间戳；"


class BotCaptureAsrProvider:
    """Per-speaker bot capture adapter: skips diarization, speaker confidence = 100%, words = []."""

    name = "bot"
    verified = True

    def transcribe(
        self,
        db: Session,
        asset: MeetingAsset,
        offset_ms: int = 0,
        asset_url: str | None = None,
    ) -> list[dict[str, Any]]:
        meta: dict[str, Any] = {}
        if getattr(asset, "metadata_json", None):
            try:
                loaded = json.loads(asset.metadata_json)
                if isinstance(loaded, dict):
                    meta = loaded
            except json.JSONDecodeError:
                meta = {}

        raw_tracks: Any = meta.get("tracks") or meta.get("segments")
        if raw_tracks is None and getattr(asset, "storage_path", None):
            path = Path(asset.storage_path)
            if path.exists():
                text_body = path.read_text(encoding="utf-8", errors="ignore").strip()
                if text_body.startswith("[") or text_body.startswith("{"):
                    try:
                        parsed = json.loads(text_body)
                        if isinstance(parsed, list):
                            raw_tracks = parsed
                        elif isinstance(parsed, dict):
                            raw_tracks = parsed.get("tracks") or parsed.get("segments") or [parsed]
                    except json.JSONDecodeError:
                        raw_tracks = None
                elif text_body and meta.get("speaker_name"):
                    raw_tracks = [
                        {
                            "speaker_name": meta["speaker_name"],
                            "speaker_label": meta.get("speaker_label") or meta["speaker_name"],
                            "start_ms": int(meta.get("start_ms") or 0),
                            "end_ms": int(meta.get("end_ms") or 0),
                            "text": text_body,
                        }
                    ]

        if not isinstance(raw_tracks, list) or not raw_tracks:
            raise AsrProviderUnavailable("bot 采集适配器需要提供逐说话人音轨或分段数据（tracks/segments）")

        segments: list[dict[str, Any]] = []
        for idx, track in enumerate(raw_tracks):
            if not isinstance(track, dict):
                continue
            text = str(track.get("text") or "").strip()
            if not text:
                continue
            speaker_name = str(track.get("speaker_name") or track.get("speaker") or "").strip() or None
            speaker_label = str(track.get("speaker_label") or speaker_name or f"speaker-{idx}").strip()
            start_ms = int(track.get("start_ms") or 0) + offset_ms
            end_ms = max(start_ms, int(track.get("end_ms") or start_ms) + offset_ms)
            segments.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "speaker_label": speaker_label,
                    "speaker_name": speaker_name,
                    "text": text,
                    # Per-speaker bot streams carry no word-level timestamps; keep empty per policy.
                    "words": [],
                    # Platform-attributed speaker identity is authoritative (100%).
                    "confidence": 1.0,
                }
            )
        if not segments:
            raise AsrProviderUnavailable("bot 采集适配器未解析出有效说话人文本分段")
        return segments


_PROVIDERS: dict[str, type] = {
    "dashscope": DashScopeAsrProvider,
    "funasr": FunAsrProvider,
    "whisperx": WhisperXProvider,
    "bot": BotCaptureAsrProvider,
}


def get_asr_provider(name: str | None = None) -> AsrProvider:
    key = (name or get_settings().asr_provider).lower()
    provider_type = _PROVIDERS.get(key)
    if provider_type is None:
        raise AsrProviderUnavailable(f"未知 ASR Provider：{key}，只允许 dashscope/funasr/whisperx/bot")
    return provider_type()


def provider_catalog() -> list[dict[str, Any]]:
    """Operator-facing catalog; unverified adapters are labelled as such."""
    statuses = {"dashscope": "default", "bot": "bot_per_speaker"}
    return [
        {
            "name": provider.name,
            "verified": provider.verified,
            "status": statuses.get(provider.name, "skeleton_unverified"),
        }
        for provider in (cls() for cls in _PROVIDERS.values())
    ]
