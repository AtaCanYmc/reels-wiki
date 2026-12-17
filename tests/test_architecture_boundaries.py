"""AR-2: layer boundaries of the Python package, enforced with the standard-library ``ast`` module.

Layers (see ROADMAP.md, "Product direction and architecture"):

- core: shared kernel, imports nothing else from ``reels_wiki``
- capture: ``ingestion``, ``storage``
- processing: ``pipeline.extractor``, ``pipeline.synthesizer``, ``extractors``, ``providers``, ``knowledge``, ``prompts``
- knowledge: ``library`` (new)
- orchestration: ``pipeline.runner``, ``pipeline.lease``, ``pipeline.library_sync`` and the ``pipeline`` package facade
- integration: ``vault``, ``integrations``, ``interfaces`` (may import anything)

``KNOWN_VIOLATIONS`` lists today's exceptions with the task that removes each. It may only shrink.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1] / "src" / "reels_wiki"

FORBIDDEN: dict[str, set[str]] = {
    "core": {"capture", "processing", "knowledge", "orchestration", "integration"},
    "capture": {"processing", "knowledge", "orchestration", "integration"},
    "processing": {"capture", "knowledge", "orchestration", "integration"},
    "knowledge": {"capture", "processing", "orchestration", "integration"},
    "orchestration": {"integration"},
    "integration": set(),
}

# (importer module, imported module) -> task that removes it
# AR-6 removed the last three (runner -> vault.context, runner -> vault.writer, synthesizer -> vault.context):
# the runner and the synthesizer now reach Obsidian only through core.exporter.
KNOWN_VIOLATIONS: dict[tuple[str, str], str] = {}
MAX_KNOWN_VIOLATIONS = 0  # lower this when a task removes an entry; never raise it


def layer_of(module: str) -> str:
    head = module.split(".", 1)[0]
    if module in ("pipeline", "pipeline.runner", "pipeline.lease", "pipeline.library_sync"):  # the package facade re-exports the runner
        return "orchestration"
    if head == "pipeline" or head in ("extractors", "providers", "knowledge", "prompts"):
        return "processing"
    if head in ("ingestion", "storage"):
        return "capture"
    if head == "library":
        return "knowledge"
    if head in ("vault", "integrations", "interfaces"):
        return "integration"
    if head in ("core", "__init__", "__main__", ""):
        return "core"
    raise AssertionError(f"module {module!r} has no layer; add it to layer_of()")


def module_name(path: Path, root: Path = PKG) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1] or ["__init__"]
    return ".".join(parts)


def internal_imports(path: Path, root: Path = PKG) -> set[str]:
    """Absolute module names (without the ``reels_wiki.`` prefix) that ``path`` imports from the package."""
    mod = module_name(path, root)
    is_pkg = path.name == "__init__.py"
    base = mod.split(".") if is_pkg else mod.split(".")[:-1]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = base[: len(base) - (node.level - 1)] if node.level > 1 else base
                target = ".".join([*anchor, *(node.module.split(".") if node.module else [])])
            elif node.module and node.module.startswith("reels_wiki"):
                target = node.module.removeprefix("reels_wiki").lstrip(".")
            else:
                continue
            if node.module is None and not target:
                found.add("__init__")  # ``from .. import __version__``: a name from the package root
            elif node.module is None:
                found.update(f"{target}.{a.name}" for a in node.names)
            else:
                found.add(target)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("reels_wiki."):
                    found.add(alias.name.removeprefix("reels_wiki."))
    return {f for f in found if f and f != mod}


def all_edges() -> list[tuple[str, str]]:
    edges = []
    for path in sorted(PKG.rglob("*.py")):
        src = module_name(path)
        edges.extend((src, dst) for dst in sorted(internal_imports(path)))
    return edges


def violations() -> list[tuple[str, str]]:
    return [(src, dst) for src, dst in all_edges() if layer_of(dst) in FORBIDDEN[layer_of(src)]]


def test_every_module_has_a_layer() -> None:
    for path in PKG.rglob("*.py"):
        layer_of(module_name(path))


def test_no_new_forbidden_imports() -> None:
    new = [edge for edge in violations() if edge not in KNOWN_VIOLATIONS]
    assert not new, "forbidden layer imports (see tests/test_architecture_boundaries.py): " + ", ".join(f"{a} -> {b}" for a, b in new)


def test_allowlist_only_shrinks_and_has_no_stale_entries() -> None:
    assert len(KNOWN_VIOLATIONS) <= MAX_KNOWN_VIOLATIONS
    stale = set(KNOWN_VIOLATIONS) - set(violations())
    assert not stale, f"remove fixed entries from KNOWN_VIOLATIONS and lower MAX_KNOWN_VIOLATIONS: {sorted(stale)}"


def test_core_imports_nothing_from_the_package() -> None:
    assert [e for e in all_edges() if layer_of(e[0]) == "core" and layer_of(e[1]) != "core"] == []


def test_nothing_below_integration_imports_an_obsidian_module() -> None:
    offenders = [(a, b) for a, b in all_edges() if layer_of(a) != "integration" and "obsidian" in b.lower()]
    assert offenders == []


@pytest.mark.parametrize(
    "source",
    ["from ..vault.writer import write_synthesis\n", "from reels_wiki.interfaces import cli\n", "import reels_wiki.vault.search\n"],
)
def test_detector_catches_a_forbidden_import(tmp_path: Path, source: str) -> None:
    fake_pkg = tmp_path / "reels_wiki"
    (fake_pkg / "storage").mkdir(parents=True)
    probe = fake_pkg / "storage" / "probe.py"
    probe.write_text(source, encoding="utf-8")
    edges = internal_imports(probe, fake_pkg)
    assert edges
    assert all(layer_of(dst) in FORBIDDEN["capture"] for dst in edges)
