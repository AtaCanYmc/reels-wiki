"""Knowledge extraction contract, version 1 (KN-1).

The model writes statements and cites evidence by per-request aliases (``E1``..``En``). It never writes
quotations, timestamps or URLs: the application resolves every excerpt and time from stored evidence.
These models are the wire contract; ``knowledge.extraction`` validates candidates against the evidence
that was actually sent and maps aliases back to stored evidence ids.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .text import normalize_for_id

KNOWLEDGE_CONTRACT_VERSION = 1

ItemKind = Literal[
    "product", "brand", "idea", "technique", "concept", "business_idea", "design_reference", "fact", "how_to"
]
Assertion = Literal["source_claim", "opinion", "observation", "instruction"]
EntityType = Literal["product", "brand", "person", "organization", "tool", "place", "concept"]
RejectionReason = Literal[
    "schema", "no_evidence", "unknown_evidence", "out_of_chunk", "duplicate",
    "unsupported_number", "unsupported_timestamp", "unsupported_url", "empty_statement", "over_limit",
]

MAX_ITEMS_PER_CHUNK = 20
MAX_REFS_PER_ITEM = 8
MAX_ENTITIES_PER_ITEM = 10
MAX_TAGS_PER_ITEM = 6

ALIAS_RE = re.compile(r"^E[1-9][0-9]{0,3}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CitedText(_Strict):
    text: str = Field(max_length=1200)
    evidence_refs: list[str] = Field(default_factory=list)


class ExtractedEntity(_Strict):
    name: str = Field(min_length=1, max_length=120)
    type: EntityType


class ExtractedItem(_Strict):
    """One candidate. Limits on references, entities and tags are checked by the validator, not here, so an
    over-long list rejects one item (``over_limit``) instead of the whole response."""

    kind: ItemKind
    assertion: Assertion
    title: str = Field(max_length=120)
    statement: str = Field(max_length=600)
    details: str | None = Field(default=None, max_length=1500)
    evidence_refs: list[str] = Field(default_factory=list)
    entities: list[ExtractedEntity] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)


class KnowledgeExtraction(_Strict):
    """Model output, contract version 1. ``extra="forbid"`` rejects quotations, timestamps and URLs."""

    contract_version: Literal[1] = 1
    keep: bool
    skip_reason: str | None = None
    summary: CitedText | None = None
    items: list[ExtractedItem] = Field(default_factory=list)
    next_step: CitedText | None = None


def knowledge_item_id(source_id: str, kind: str, evidence_ids: list[str], statement: str,
                      contract_version: int = KNOWLEDGE_CONTRACT_VERSION) -> str:
    """``ki_`` + sha256 over contract version, source, kind, sorted evidence ids and normalized statement."""
    key = "\x1f".join([str(contract_version), source_id, kind, ",".join(sorted(evidence_ids)), normalize_for_id(statement)])
    return "ki_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def entity_id(entity_type: str, name: str) -> str:
    return "ent_" + hashlib.sha256(f"{entity_type}\x1f{normalize_for_id(name)}".encode()).hexdigest()[:32]


# Validated results, shared by processing (knowledge.extraction) and the library store.
@dataclass
class ValidatedItem:
    item_id: str
    kind: str
    assertion: str
    title: str
    statement: str
    details: str | None
    evidence_ids: list[str]
    entities: list[ExtractedEntity]
    tags: list[str]
    confidence: float | None
    lifecycle: str = "active"


@dataclass
class Rejection:
    chunk_index: int
    candidate_index: int
    reason: str
    detail: str
    payload: dict[str, Any]


@dataclass
class KnowledgeResult:
    """Validated output of all chunks for one source. ``keep`` is True if any chunk asked to keep it."""

    source_id: str
    contract_version: int = KNOWLEDGE_CONTRACT_VERSION
    keep: bool = False
    skip_reason: str | None = None
    summary: str = ""
    summary_evidence: list[str] = field(default_factory=list)
    next_step: str = ""
    next_step_evidence: list[str] = field(default_factory=list)
    items: list[ValidatedItem] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    needs_review: bool = False
