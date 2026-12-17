"""Dependency contract: every third-party import is declared, and every
optional one degrades instead of crashing.

The upgrade's first CI run failed with
``NameError: name 'Histogram' is not defined``: the metrics module imported
``prometheus_client`` inside a ``try`` block but then referenced the names
unconditionally, so the module could not be imported in an environment
without that dependency.  The local virtualenv had the package installed by
hand, so the failure only surfaced on CI -- and, worse, the same import
chain runs while the service starts, so it would have taken production down
at boot.

Two rules keep that class of bug out:

* every third-party import under ``app/`` has to be declared in
  ``backend/requirements.txt``, or be explicitly justified as a transitive
  dependency of a declared one;
* every optional dependency has to survive being absent: the module that
  uses it is imported in a subprocess with the import blocked, and the
  fallback still has to produce a usable result.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"

#: Import name -> distribution name, for the pairs where they differ.
IMPORT_TO_DISTRIBUTION = {
    "docx": "python-docx",
    "jwt": "pyjwt",
    "multipart": "python-multipart",
    "prometheus_client": "prometheus-client",
    "pydantic_settings": "pydantic-settings",
    "sqlalchemy": "sqlalchemy",
}

#: Imports that are not declared directly but arrive with a declared
#: dependency.  Every entry has to say why.
TRANSITIVE_IMPORTS = {
    "pydantic": "pydantic-settings depends on pydantic",
    "starlette": "fastapi depends on starlette",
}

#: Optional dependencies and the module that has to survive without them.
OPTIONAL_DEPENDENCIES = ("opentelemetry", "prometheus_client")

_BLOCKER = '''
import sys
from importlib.abc import MetaPathFinder


class _Blocker(MetaPathFinder):
    def __init__(self, names):
        self._names = set(names)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in self._names:
            raise ImportError("blocked by the dependency contract test: " + fullname)
        return None


sys.meta_path.insert(0, _Blocker({names!r}))
'''

_BODIES = {
    "prometheus_client": '''
from app.observability import metrics

assert metrics.PROMETHEUS_AVAILABLE is False, "the fallback path was not taken"
metrics.record_job_outcome("transcription", "success")
metrics.observe_job_stage("transcription", "asr", 1.5)
body, content_type = metrics.metrics_payload()
text = body.decode("utf-8")
assert "# HELP" in text and "# TYPE" in text
assert "minutes_job_total" in text, "the business metrics must still be exposed"
assert 'kind="transcription"' in text, "label values must survive the fallback"
assert "minutes_job_stage_seconds_bucket" in text, "histograms need their buckets"
assert 'le="5.0"' in text, "the bucket boundary label must be rendered"
assert 'le="+Inf"' in text, "the histogram must be closed with the +Inf bucket"
assert "minutes_job_stage_seconds_count" in text
assert "minutes_job_stage_seconds_sum" in text
assert content_type.startswith("text/plain")
print("OK")
''',
    "opentelemetry": '''
from app.observability import tracing

assert tracing.OTEL_AVAILABLE is False, "the fallback path was not taken"
assert tracing.otel_enabled() is False
print("OK")
''',
}


def _declared_distributions() -> set[str]:
    """Distribution names declared in the requirement files."""
    names: set[str] = set()
    for path in (BACKEND_DIR / "requirements.txt", BACKEND_DIR / "requirements-dev.txt"):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-"):
                continue
            name = line.split("==")[0].split("[")[0].strip()
            names.add(name.lower().replace("_", "-"))
    return names


def _third_party_imports() -> dict[str, set[str]]:
    """Top-level third-party modules imported by ``app/`` and where."""
    found: dict[str, set[str]] = {}
    for path in sorted(APP_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.setdefault(alias.name.split(".")[0], set()).add(
                        str(path.relative_to(BACKEND_DIR))
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level or not node.module:
                    continue
                found.setdefault(node.module.split(".")[0], set()).add(
                    str(path.relative_to(BACKEND_DIR))
                )
    return {
        name: locations
        for name, locations in found.items()
        if name not in sys.stdlib_module_names and name != "app"
    }


def _run_without_dependency(name: str) -> subprocess.CompletedProcess[str]:
    script = _BLOCKER.format(names=[name]) + _BODIES[name]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_every_third_party_import_is_declared():
    """No import of ``app/`` may rely on a package nobody declared."""
    declared = _declared_distributions()
    undeclared: dict[str, list[str]] = {}
    for name, locations in _third_party_imports().items():
        distribution = IMPORT_TO_DISTRIBUTION.get(name, name).lower().replace("_", "-")
        if distribution in declared:
            continue
        if name in TRANSITIVE_IMPORTS or name in OPTIONAL_DEPENDENCIES:
            continue
        undeclared[name] = sorted(locations)
    assert not undeclared, (
        "这些第三方依赖没有被 backend/requirements.txt 声明，CI 与生产会缺包："
        + "; ".join(
            f"{name}（{', '.join(paths)}）" for name, paths in sorted(undeclared.items())
        )
    )


def test_prometheus_client_is_a_runtime_dependency():
    """Production ships the real client, not the degraded fallback."""
    declared = _declared_distributions()
    assert "prometheus-client" in declared, (
        "prometheus-client 必须写进 backend/requirements.txt，"
        "否则生产环境只会暴露降级后的指标"
    )


def test_every_requirement_is_exactly_pinned():
    """A floating version makes the CI image differ from every other one."""
    floating: list[str] = []
    for path in (BACKEND_DIR / "requirements.txt", BACKEND_DIR / "requirements-dev.txt"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            entry = line.strip()
            if not entry or entry.startswith("#") or entry.startswith("-"):
                continue
            if "==" not in entry:
                floating.append(f"{path.name}:{number} {entry}")
    assert not floating, (
        "这些依赖没有钉死版本，CI 每次装出来的东西都可能不一样：\n"
        + "\n".join(floating)
    )


def test_optional_dependencies_degrade_instead_of_crashing():
    """Without an optional dependency the module still imports and works."""
    for name in OPTIONAL_DEPENDENCIES:
        result = _run_without_dependency(name)
        assert result.returncode == 0, (
            f"没有 {name} 时导入失败：\n{result.stdout}\n{result.stderr}"
        )
        assert "OK" in result.stdout, result.stdout
