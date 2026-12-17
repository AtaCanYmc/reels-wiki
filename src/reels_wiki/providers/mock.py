"""Mock synthesis provider for mock mode (Studio S3): deterministic JSON, no network, no cost.

For the evidence-id contract it reads the ``E<n> [label] text`` lines of the prompt and returns one item per
evidence line (up to five), whose statement is the cited text itself, so every number, time and URL guard
passes. For the atomic note contract it returns a kept note built from the prompt. Reported token usage is
an estimate (characters / 4) so the Studio can show something comparable to a real run.
"""
from __future__ import annotations

import hashlib
import json
import re

from ..core.config import Config
from ..pipeline.synthesizer import BaseProvider

_EVIDENCE_LINE = re.compile(r"^(E[1-9][0-9]{0,3}) \[([^\]]+)\] (.+)$", re.M)
_KINDS = ("fact", "technique", "idea", "concept", "how_to")
MAX_ITEMS = 5


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _title(text: str) -> str:
    words = text.split()
    title = " ".join(words[:8])
    return title[:117] + "..." if len(title) > 120 else title


def knowledge_reply(user: str) -> dict:
    lines = _EVIDENCE_LINE.findall(user)
    if not lines:
        return {"contract_version": 1, "keep": False, "skip_reason": "mock: no evidence lines in the prompt", "items": []}
    items = []
    for n, (alias, label, text) in enumerate(lines[:MAX_ITEMS]):
        statement = text.strip()[:600]
        items.append({
            "kind": _KINDS[n % len(_KINDS)],
            "assertion": "instruction" if label.startswith("transcript") else "source_claim",
            "title": _title(statement),
            "statement": statement,
            "evidence_refs": [alias],
            "tags": ["mock"],
            "confidence": 0.5,
        })
    first_alias, _label, first_text = lines[0]
    return {
        "contract_version": 1,
        "keep": True,
        "summary": {"text": first_text.strip()[:1200], "evidence_refs": [first_alias]},
        "items": items,
    }


def atomic_reply(user: str) -> dict:
    digest = hashlib.sha256(user.encode("utf-8")).hexdigest()[:8]
    body = " ".join(user.split())[:400]
    return {
        "should_keep": True,
        "title": f"Mock note {digest}",
        "slug": f"mock-note-{digest}",
        "target_folder": "",
        "tags": ["mock"],
        "core_insight": body or "Mock insight.",
        "for_future_agent": ["Produced by the mock provider: no model was called."],
        "actionable_next_step": "Review this mock note in the Studio.",
        "related_wikilinks": [],
    }


class MockProvider(BaseProvider):
    name = "mock"

    def complete(self, system: str, user: str, cfg: Config) -> str:
        reply = knowledge_reply(user) if "## Evidence" in user else atomic_reply(user)
        out = json.dumps(reply, ensure_ascii=False)
        prompt, completion = _tokens(system + user), _tokens(out)
        self.last_usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
        return out


__all__ = ["MockProvider", "atomic_reply", "knowledge_reply"]
