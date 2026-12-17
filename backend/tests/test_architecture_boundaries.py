"""Architecture boundaries.

The layered structure is only worth something if it cannot silently rot,
so the rules are asserted mechanically instead of being left to code
review:

* ``app.domain`` holds deterministic rules and may not depend on any
  framework, ORM or transport.
* ``app.application`` holds use cases, read models and access rules.  It
  must not import the HTTP layer, and it must not import FastAPI.
* ``app.infrastructure`` holds adapters.  It must not import the HTTP
  layer or the application layer.
* ``app.api`` is the only layer allowed to depend on the layers above.
* No module may import ``app.main`` -- that module is the process entry
  point, and importing it would invert the dependency graph.

These are structural guarantees, not style preferences: they are what
keeps the "one shared Settings instance" and the "single serializer
source of truth" claims true as the codebase grows.
"""

from __future__ import annotations

import ast
import pathlib

APP_ROOT = pathlib.Path(__file__).resolve().parents[1] / "app"

#: Third-party packages that must never leak into a given layer.
FORBIDDEN_IMPORTS: dict[str, set[str]] = {
    "domain": {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "pydantic",
        "requests",
        "httpx",
        "docx",
        "reportlab",
        "jwt",
        "bcrypt",
    },
    "application": {"fastapi", "starlette"},
    "infrastructure": {"fastapi", "starlette"},
}

#: Internal layers a given layer may import (``app.<name>``).
ALLOWED_LAYER_IMPORTS: dict[str, set[str]] = {
    "domain": set(),
    "application": {"domain"},
    "infrastructure": {"domain"},
    "api": {"domain", "application", "infrastructure"},
}


def _layer_of(path: pathlib.Path) -> str | None:
    """Return the layer a module belongs to, or None for shared kernel code."""
    try:
        relative = path.relative_to(APP_ROOT)
    except ValueError:
        return None
    parts = relative.parts
    if parts[0] in {"domain", "application", "infrastructure", "api"}:
        return parts[0]
    return None


def _iter_modules() -> list[pathlib.Path]:
    return sorted(p for p in APP_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _imported_names(tree: ast.Module) -> list[tuple[str, list[str]]]:
    """Return ``(module_root, [names])`` for every import in the file."""
    found: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name.split(".")[0], [alias.name]))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # relative import: resolved by the caller
            root = (node.module or "").split(".")[0]
            found.append((root, [node.module or ""]))
    return found


def _relative_import_targets(tree: ast.Module, package_parts: list[str]) -> set[str]:
    """Absolute dotted targets of every relative import in the file.

    A relative import with ``level`` N is anchored N-1 packages above the
    importing module's own package, so the anchor has to be resolved
    against that package -- otherwise a ``from ...models import`` inside
    ``app/api/routers/`` would be misread as pointing at the local
    ``app.api.routers.models``.
    """
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if not node.level:
                continue
            anchor = package_parts[: len(package_parts) - (node.level - 1)]
            module = node.module or ""
            if module:
                anchor = anchor + module.split(".")
            targets.add(".".join(anchor))
    return targets


def _package_parts(path: pathlib.Path) -> list[str]:
    relative = path.relative_to(APP_ROOT)
    return ["app"] + list(relative.parts[:-1])


def test_layer_modules_exist():
    for layer in ("domain", "application", "infrastructure", "api"):
        assert (APP_ROOT / layer).is_dir(), f"missing layer directory: {layer}"


def test_no_layer_imports_a_forbidden_framework():
    violations: list[str] = []
    for path in _iter_modules():
        layer = _layer_of(path)
        if layer is None:
            continue
        forbidden = FORBIDDEN_IMPORTS.get(layer, set())
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for root, _names in _imported_names(tree):
            if root in forbidden:
                violations.append(f"{path.relative_to(APP_ROOT)} imports {root}")
    assert not violations, "framework leakage:\n  " + "\n  ".join(violations)


def test_layers_do_not_import_higher_layers():
    violations: list[str] = []
    for path in _iter_modules():
        layer = _layer_of(path)
        if layer is None:
            continue
        allowed = ALLOWED_LAYER_IMPORTS.get(layer, set())
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target in _relative_import_targets(tree, _package_parts(path)):
            parts = target.split(".")
            if len(parts) < 2:
                continue
            imported_layer = parts[1]
            if imported_layer not in {"domain", "application", "infrastructure", "api"}:
                continue
            if imported_layer == layer:
                continue  # a layer may always use its own modules
            if imported_layer not in allowed:
                violations.append(
                    f"{path.relative_to(APP_ROOT).as_posix()} ({layer}) imports {imported_layer}"
                )
    assert not violations, "layer inversion:\n  " + "\n  ".join(violations)


def test_entry_point_is_not_imported_from_anywhere():
    """``app.main`` is the process entry point; importing it inverts the graph."""
    offenders: list[str] = []
    for path in _iter_modules():
        if path.name == "main.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target in _relative_import_targets(tree, _package_parts(path)):
            if target.startswith("app.main"):
                offenders.append(str(path.relative_to(APP_ROOT)))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and not node.level:
                if (node.module or "").startswith("app.main"):
                    offenders.append(str(path.relative_to(APP_ROOT)))
    assert not offenders, "app.main imported by:\n  " + "\n  ".join(sorted(set(offenders)))


def test_main_is_a_thin_shell():
    source = (APP_ROOT / "main.py").read_text(encoding="utf-8")
    lines = source.splitlines()
    assert len(lines) < 300, f"app/main.py is {len(lines)} lines; the shell must stay small"
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                assert not (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in {"app", "router"}
                ), "route handlers must live in app/api/routers/, not in app/main.py"


def test_only_the_factory_builds_the_application():
    builders: list[str] = []
    for path in _iter_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "FastAPI":
                    builders.append(path.relative_to(APP_ROOT).as_posix())
    assert builders == ["api/app.py"], f"FastAPI() must be constructed in api/app.py only, got {builders}"


def test_routers_use_the_router_object():
    """A route registered on ``app`` bypasses the router abstraction."""
    offenders: list[str] = []
    for path in sorted((APP_ROOT / "api" / "routers").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if isinstance(owner, ast.Name) and owner.id == "app":
                    offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders, "routes must be declared on a router:\n  " + "\n  ".join(offenders)


def test_domain_rules_stay_pure():
    """The domain layer must not grow imports of the outside world."""
    for path in sorted((APP_ROOT / "domain").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif node.level == 0:
                    names = [(node.module or "").split(".")[0]]
                else:
                    names = []
                for name in names:
                    assert name in {"typing", "__future__"}, (
                        f"{path.relative_to(APP_ROOT)} may only import typing in the domain layer"
                    )
