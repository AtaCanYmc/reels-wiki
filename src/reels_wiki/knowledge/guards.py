"""Deterministic support guards for extracted statements (KN-2). No model is involved.

An item whose statement or details contain a clock time, a number or a URL that appears in none of its
cited evidence texts is kept but flagged ``needs_review``: it is never stored silently as supported, and
never dropped either, because the evidence may say the same thing in words ("ten" for "10").
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from ..core.models import EvidenceSegment

TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"'()]+|\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|ai|co|tr|me|so|gg|xyz)\b(?:/[^\s<>\"'()]*)?",
    re.IGNORECASE,
)
_TRAILING = ".,;:!?)]}'\""


def _norm_number(token: str) -> str:
    return token.replace(",", "").replace(".", "")


def _norm_url(url: str) -> str:
    u = url.lower().rstrip(_TRAILING)
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u.rstrip("/")


def unsupported_reasons(texts: Iterable[str], cited: list[EvidenceSegment]) -> list[str]:
    """Reasons, in a fixed order, for content in ``texts`` that the cited evidence does not contain:
    ``unsupported_timestamp``, ``unsupported_number`` and ``unsupported_url``.

    Numbers are compared without separators (``1,000`` == ``1.000`` == ``1000``). URLs are compared without
    scheme, ``www.`` and trailing slash or punctuation, and must match exactly, so a model cannot extend a
    cited domain into an invented path.
    """
    text = unicodedata.normalize("NFKC", " ".join(t for t in texts if t))
    haystack = unicodedata.normalize("NFKC", " ".join(s.text for s in cited))
    reasons: list[str] = []
    if any(t not in haystack for t in TIME_RE.findall(text)):
        reasons.append("unsupported_timestamp")
    known_urls = {_norm_url(u) for u in URL_RE.findall(haystack)}
    urls = URL_RE.findall(text)
    without = URL_RE.sub(" ", TIME_RE.sub(" ", text))
    known_numbers = {_norm_number(n) for n in NUMBER_RE.findall(haystack)}
    if any(_norm_number(n) not in known_numbers for n in NUMBER_RE.findall(without)):
        reasons.append("unsupported_number")
    if any(_norm_url(u) not in known_urls for u in urls):
        reasons.append("unsupported_url")
    return reasons


__all__ = ["unsupported_reasons"]
