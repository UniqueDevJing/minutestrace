"""Upload type policy.

Two independent checks protect the ingest path: the declared media type
must match the extension, and the bytes must match the extension too
(magic-number sniffing).  Both tables are pure data plus pure functions,
so they can be tested without touching the filesystem."""

from __future__ import annotations

# extension -> (canonical media type, accepted declared types)
_ALLOWED_UPLOAD_TYPES: dict[str, tuple[str, set[str]]] = {
    ".txt": ("text/plain", {"text/plain"}),
    ".md": ("text/markdown", {"text/markdown", "text/plain"}),
    ".srt": ("application/x-subrip", {"application/x-subrip", "text/plain", "application/octet-stream"}),
    ".vtt": ("text/vtt", {"text/vtt", "text/plain", "application/octet-stream"}),
    ".pdf": ("application/pdf", {"application/pdf"}),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ),
    ".mp3": ("audio/mpeg", {"audio/mpeg", "audio/mp3"}),
    ".wav": ("audio/wav", {"audio/wav", "audio/x-wav"}),
    ".m4a": ("audio/mp4", {"audio/mp4", "audio/x-m4a"}),
    ".mp4": ("video/mp4", {"video/mp4"}),
}

ALLOWED_UPLOAD_TYPES = _ALLOWED_UPLOAD_TYPES


def upload_magic_ok(extension: str, prefix: bytes) -> bool:
    """Reject files whose bytes do not match the claimed extension."""
    if extension in {".txt", ".md", ".srt", ".vtt"}:
        if b"\x00" in prefix:
            return False
        try:
            prefix.decode("utf-8")
        except UnicodeDecodeError:
            # A multi-byte character may be split at the prefix boundary.
            try:
                prefix[:-3].decode("utf-8")
            except UnicodeDecodeError:
                return False
        return True
    if extension == ".pdf":
        return prefix.startswith(b"%PDF-")
    if extension == ".docx":
        return prefix.startswith(b"PK\x03\x04")
    if extension == ".wav":
        return prefix[:4] == b"RIFF" and prefix[8:12] == b"WAVE"
    if extension in {".mp4", ".m4a"}:
        return prefix[4:8] == b"ftyp"
    if extension == ".mp3":
        return prefix.startswith(b"ID3") or (len(prefix) > 1 and prefix[0] == 0xFF and prefix[1] & 0xE0 == 0xE0)
    return False
