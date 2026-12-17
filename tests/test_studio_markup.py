"""Studio page structure: every panel is its own top-level <section> under <main>.

showPanel() hides every section.panel except the open one. If a panel is left
unclosed, the panels after it become its children and stay invisible even when
they are "shown" (the blank #diagnostics regression after the PR 40/41 merge).
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1] / "src" / "reels_wiki" / "interfaces" / "studio"
CHECKED = {"main", "section", "div", "form", "nav", "details", "table", "ul", "ol"}


class _Structure(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str]] = []
        self.panels: dict[str, list[str]] = {}
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in CHECKED:
            return
        a = dict(attrs)
        ident = a.get("id") or ""
        if tag == "section" and "panel" in (a.get("class") or "").split():
            self.panels[ident] = [t for t, _ in self.stack]
            self.panels[ident + "@ancestors"] = [i for t, i in self.stack if t == "section"]
        self.stack.append((tag, ident))

    def handle_endtag(self, tag: str) -> None:
        if tag not in CHECKED:
            return
        if not self.stack or self.stack[-1][0] != tag:
            open_tag = self.stack[-1] if self.stack else None
            self.errors.append(f"</{tag}> at line {self.getpos()[0]} closes {open_tag}")
            return
        self.stack.pop()


def _parse() -> _Structure:
    parser = _Structure()
    parser.feed((STUDIO / "index.html").read_text(encoding="utf-8"))
    parser.close()
    return parser


def test_studio_markup_is_balanced() -> None:
    parser = _parse()
    assert parser.errors == []
    assert parser.stack == [], f"unclosed elements: {parser.stack}"


def test_every_panel_is_a_direct_child_of_main() -> None:
    parser = _parse()
    panels = {k: v for k, v in parser.panels.items() if not k.endswith("@ancestors")}
    assert panels, "no section.panel found"
    for ident, ancestors in panels.items():
        assert parser.panels[ident + "@ancestors"] == [], f"{ident} is nested inside {parser.panels[ident + '@ancestors']}"
        assert ancestors[-1] == "main", f"{ident} parent is {ancestors[-1]}, expected main"


def test_nav_buttons_and_js_panels_match_sections() -> None:
    html = (STUDIO / "index.html").read_text(encoding="utf-8")
    app = (STUDIO / "app.js").read_text(encoding="utf-8")
    sections = set(re.findall(r'<section id="panel-([a-z]+)" class="panel"', html))
    nav = set(re.findall(r'data-panel="([a-z]+)"', html))
    registry = re.search(r"const PANELS = new Map\(Object\.entries\(\{(.*?)\}\)\)", app)
    assert registry, "PANELS registry not found in app.js"
    js = set(re.findall(r"(\w+):\s*\w+", registry.group(1)))
    assert nav <= sections, f"nav buttons without a panel: {nav - sections}"
    assert js == sections, f"app.js panels {sorted(js)} != index.html panels {sorted(sections)}"
