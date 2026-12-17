"""Evidence-id knowledge extraction (KN-1): evidence windows, candidate validation and the AtomicNote adapter.

The model sees evidence as numbered aliases (``E1``..``En``) that are unique per chunk, so an id it invents
matches nothing. Validation runs without the model: unknown or out-of-chunk aliases, missing citations,
empty statements and over-long lists are rejected and logged; numbers or clock times that appear in no
cited evidence text keep the item but mark it ``needs_review``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from ..core.artifact_v3 import upgrade_artifact_v3
from ..core.knowledge import (
    MAX_ENTITIES_PER_ITEM,
    MAX_ITEMS_PER_CHUNK,
    MAX_REFS_PER_ITEM,
    MAX_TAGS_PER_ITEM,
    ExtractedItem,
    KnowledgeExtraction,
    KnowledgeResult,
    Rejection,
    ValidatedItem,
    knowledge_item_id,
)
from ..core.models import AtomicNoteSynthesis, EvidenceSegment, RawReelArtifact

_FOR_FUTURE_AGENT_KINDS = ("technique", "how_to")


def _fmt_ms(ms: int) -> str:
    secs = ms // 1000
    return f"{secs // 60:02d}:{secs % 60:02d}"


@dataclass
class EvidenceChunk:
    """Evidence sent in one model request. ``aliases`` maps ``E<n>`` to stored evidence ids."""

    index: int
    aliases: dict[str, str]
    segments: dict[str, EvidenceSegment]
    lines: list[str]

    def render(self) -> str:
        return "\n".join(self.lines)


@dataclass
class EvidenceWindow:
    source_id: str
    chunks: list[EvidenceChunk]
    all_ids: dict[str, EvidenceSegment]

    def alias_owner(self, alias: str) -> int | None:
        for chunk in self.chunks:
            if alias in chunk.aliases:
                return chunk.index
        return None


def _line(alias: str, seg: EvidenceSegment) -> str:
    label = seg.modality or str(seg.source_type)
    if seg.start_ms is not None:
        end = seg.end_ms if seg.end_ms is not None else seg.start_ms
        label = f"{label} {_fmt_ms(seg.start_ms)}-{_fmt_ms(end)}"
    text = " ".join(seg.text.split())
    return f"{alias} [{label}] {text}"


def build_evidence_window(artifact: RawReelArtifact, max_chars_per_chunk: int) -> EvidenceWindow:
    """Split the artifact's evidence into chunks on segment boundaries. Aliases restart at E1 in each chunk.

    A segment longer than the budget gets a chunk of its own; it is never cut, so cited text stays whole.
    """
    v3 = upgrade_artifact_v3(artifact)
    segments = [s for s in v3.evidence if s.text.strip()]
    chunks: list[EvidenceChunk] = []
    current: EvidenceChunk | None = None
    used = 0
    for seg in segments:
        n = (len(current.aliases) + 1) if current else 1
        line = _line(f"E{n}", seg)
        if current is None or (used + len(line) > max_chars_per_chunk and current.aliases):
            current = EvidenceChunk(index=len(chunks), aliases={}, segments={}, lines=[])
            chunks.append(current)
            used = 0
            line = _line("E1", seg)
        alias = f"E{len(current.aliases) + 1}"
        current.aliases[alias] = seg.id
        current.segments[seg.id] = seg
        current.lines.append(line)
        used += len(line) + 1
    return EvidenceWindow(source_id=v3.source_id or "", chunks=chunks, all_ids={s.id: s for s in segments})


_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")


def _norm_number(token: str) -> str:
    return token.replace(",", "").replace(".", "")


def _unsupported(statement: str, cited: list[EvidenceSegment]) -> str | None:
    """Return ``unsupported_timestamp`` or ``unsupported_number`` when the statement has a clock time or number
    that appears in none of the cited texts. Digits are compared after removing separators (1,000 == 1.000)."""
    text = unicodedata.normalize("NFKC", statement)
    haystack = unicodedata.normalize("NFKC", " ".join(s.text for s in cited))
    for t in _TIME_RE.findall(text):
        if t not in haystack:
            return "unsupported_timestamp"
    text_wo_times = _TIME_RE.sub(" ", text)
    known = {_norm_number(n) for n in _NUMBER_RE.findall(haystack)}
    for n in _NUMBER_RE.findall(text_wo_times):
        if _norm_number(n) not in known:
            return "unsupported_number"
    return None


def _resolve_refs(refs: list[str], chunk: EvidenceChunk, window: EvidenceWindow) -> tuple[list[str], str | None, str]:
    ids: list[str] = []
    for ref in refs:
        alias = ref.strip()
        if alias in chunk.aliases:
            eid = chunk.aliases[alias]
            if eid not in ids:
                ids.append(eid)
            continue
        owner = window.alias_owner(alias)
        # an alias from another chunk names different evidence there: never map it
        return [], ("out_of_chunk" if owner is not None else "unknown_evidence"), alias
    return ids, None, ""


def validate_chunk(raw: dict[str, Any], chunk: EvidenceChunk, window: EvidenceWindow, result: KnowledgeResult) -> None:
    """Validate one parsed model response and merge it into ``result``. Raises ``ValidationError`` when the
    response as a whole breaks the contract, so the caller can ask the model to repair it."""
    parsed = KnowledgeExtraction.model_validate(raw)
    if parsed.keep:
        result.keep = True
    elif not result.skip_reason:
        result.skip_reason = (parsed.skip_reason or "").strip() or "Not worth keeping (no reason given by model)"

    for target, label in ((parsed.summary, "summary"), (parsed.next_step, "next_step")):
        if target is None or not target.text.strip():
            continue
        ids, _err, _alias = _resolve_refs(target.evidence_refs, chunk, window)
        if label == "summary" and not result.summary:
            result.summary, result.summary_evidence = target.text.strip(), ids
        elif label == "next_step" and not result.next_step:
            result.next_step, result.next_step_evidence = target.text.strip(), ids

    raw_items = raw.get("items") or []
    seen = {it.item_id: it for it in result.items}
    for idx, item in enumerate(parsed.items):
        payload = raw_items[idx] if idx < len(raw_items) and isinstance(raw_items[idx], dict) else {}

        def reject(reason: str, detail: str = "", *, _idx: int = idx, _payload: dict = payload) -> None:
            result.rejections.append(Rejection(chunk.index, _idx, reason, detail, _payload))

        if idx >= MAX_ITEMS_PER_CHUNK:
            reject("over_limit", f"more than {MAX_ITEMS_PER_CHUNK} items in one chunk")
            continue
        if not item.statement.strip():
            reject("empty_statement")
            continue
        if not item.evidence_refs:
            reject("no_evidence")
            continue
        if len(item.evidence_refs) > MAX_REFS_PER_ITEM or len(item.entities) > MAX_ENTITIES_PER_ITEM or len(item.tags) > MAX_TAGS_PER_ITEM:
            reject("over_limit", "references, entities or tags over the limit")
            continue
        ids, err, alias = _resolve_refs(item.evidence_refs, chunk, window)
        if err:
            reject(err, alias)
            continue
        validated = _validated(item, ids, window.source_id)
        guard = _unsupported(item.statement, [chunk.segments[i] for i in ids])
        if guard:
            validated.lifecycle = "needs_review"
            reject(guard, "kept for review")
        if validated.item_id in seen:
            prior = seen[validated.item_id]
            prior.evidence_ids += [i for i in validated.evidence_ids if i not in prior.evidence_ids]
            reject("duplicate", validated.item_id)
            continue
        seen[validated.item_id] = validated
        result.items.append(validated)


def _validated(item: ExtractedItem, ids: list[str], source_id: str) -> ValidatedItem:
    tags: list[str] = []
    for t in item.tags:
        clean = t.strip().lstrip("#").lower()
        if clean and clean not in tags:
            tags.append(clean)
    return ValidatedItem(
        item_id=knowledge_item_id(source_id, item.kind, ids, item.statement),
        kind=item.kind,
        assertion=item.assertion,
        title=item.title.strip() or item.statement.strip()[:120],
        statement=item.statement.strip(),
        details=(item.details or "").strip() or None,
        evidence_ids=ids,
        entities=item.entities,
        tags=tags,
        confidence=item.confidence,
    )


def finalize(result: KnowledgeResult) -> KnowledgeResult:
    """If the model wanted to keep the source but every item was rejected, flag it for review, never skip it."""
    if result.keep and not result.items and result.rejections:
        result.needs_review = True
    return result


def to_atomic_note(result: KnowledgeResult) -> AtomicNoteSynthesis:
    """Adapter so ``synthesize()`` keeps returning ``AtomicNoteSynthesis`` in knowledge mode.

    Folder and wikilinks are not chosen by the model: entity names become link candidates that
    ``normalize_synthesis`` resolves against the vault, and the folder falls back to the vault default.
    """
    if not result.keep:
        return AtomicNoteSynthesis(should_keep=False, skip_reason=result.skip_reason or "Not worth keeping")
    active = [i for i in result.items if i.lifecycle == "active"] or result.items
    title = active[0].title if active else ""
    if not title:
        title = (result.summary.split(".")[0] if result.summary else "")[:120]
    core = result.summary or (active[0].statement if active else "")
    if not title.strip() or not core.strip():
        return AtomicNoteSynthesis(should_keep=False, skip_reason="Kept by the model but no item passed validation; needs review")
    tags: list[str] = []
    links: list[str] = []
    for item in active:
        tags += [t for t in item.tags if t not in tags]
        links += [e.name for e in item.entities if e.name not in links]
    return AtomicNoteSynthesis(
        should_keep=True,
        title=title,
        tags=tags[:8],
        core_insight=core,
        for_future_agent=[i.statement for i in active if i.kind in _FOR_FUTURE_AGENT_KINDS],
        actionable_next_step=result.next_step,
        related_wikilinks=links,
    )
