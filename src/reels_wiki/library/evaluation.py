"""Offline retrieval evaluation (LB-4), importable by the benchmark script and the Developer Studio (S6).

Scores search methods on a frozen corpus with graded relevance. Metrics per method, overall and per language
subset (tr, en, cross): nDCG@10 (gain 2^g - 1), Recall@20 and MRR@10 over answerable queries; for unanswerable
queries the share that returned nothing; p50 and p95 latency. Reports carry the corpus fingerprint and the
search policy versions so runs can be compared.

Only the ``lexical`` method (the library's FTS5 search) is built here. Other methods are passed in as builders
by callers in a layer that may import them (``benchmarks/eval_retrieval.py`` adds the vault ``blend``). Every
run indexes a temporary copy of the corpus, never the user's library. Vector methods and fusion stay out until
LB-5 (D5, D6).
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from ..core.models import EvidenceSegment, RawReelArtifact
from ..core.text import SEARCH_NORMALIZATION_VERSION
from .search import search as library_search
from .store import LibraryStore

DATA_DIR = Path(__file__).resolve().parent / "retrieval_eval"
DEFAULT_CORPUS = DATA_DIR / "corpus_v1.jsonl"
DEFAULT_QUERIES = DATA_DIR / "queries_v1.jsonl"
DEFAULT_BASELINE = DATA_DIR / "baseline_v1.json"
METRIC_KEYS = ("ndcg@10", "recall@20", "mrr@10", "unanswerable_empty")
TOLERANCE = 0.001

Runner = Callable[[str], list[str]]
Builder = Callable[[list[dict[str, Any]], Path], Runner]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def fingerprint(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def _shortcode(n: int) -> str:
    return f"BENCH{n:06d}"


def _artifact(n: int, doc: dict[str, Any]) -> RawReelArtifact:
    code = _shortcode(n)
    ev = [EvidenceSegment(id=f"cap-{n:04d}", source_type="caption", text=doc["caption"])]
    if doc.get("transcript"):
        ev.append(EvidenceSegment(id=f"aud-{n:04d}", source_type="audio", text=doc["transcript"]))
    return RawReelArtifact(shortcode=code, url=f"https://www.instagram.com/reel/{code}/", title=doc["title"],
                           caption=doc["caption"], transcript=doc.get("transcript", ""), evidence=ev)


def build_lexical(corpus: list[dict[str, Any]], workdir: Path) -> Runner:
    store = LibraryStore(workdir / "library")
    by_source: dict[str, str] = {}
    with store.transaction() as conn:
        for n, doc in enumerate(corpus, 1):
            res = store.import_artifact(_artifact(n, doc), storage_path=f"sources/reels/{_shortcode(n)}.json", conn=conn)
            by_source[res["source_id"]] = doc["doc_id"]

    def run(query: str) -> list[str]:
        out: list[str] = []
        for hit in library_search(store, query, limit=20).hits:
            doc_id = by_source.get(hit.source_id)
            if doc_id and doc_id not in out:
                out.append(doc_id)
        return out

    return run


def ndcg_at(ranked: list[str], qrels: dict[str, int], k: int) -> float:
    dcg = sum((2 ** qrels.get(d, 0) - 1) / math.log2(i + 2) for i, d in enumerate(ranked[:k]))
    ideal = sorted(qrels.values(), reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg > 0 else 0.0


def recall_at(ranked: list[str], qrels: dict[str, int], k: int) -> float:
    relevant = {d for d, g in qrels.items() if g > 0}
    return len(relevant & set(ranked[:k])) / len(relevant) if relevant else 0.0


def mrr_at(ranked: list[str], qrels: dict[str, int], k: int) -> float:
    for i, d in enumerate(ranked[:k]):
        if qrels.get(d, 0) > 0:
            return 1.0 / (i + 1)
    return 0.0


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]

    def mean(key: str, pool: list[dict[str, Any]]) -> float:
        return round(statistics.fmean(r[key] for r in pool), 4) if pool else 0.0

    return {
        "queries": len(rows),
        "answerable": len(answerable),
        "ndcg@10": mean("ndcg@10", answerable),
        "recall@20": mean("recall@20", answerable),
        "mrr@10": mean("mrr@10", answerable),
        "unanswerable_empty": round(sum(1 for r in unanswerable if r["returned"] == 0) / len(unanswerable), 4) if unanswerable else 0.0,
    }


def evaluate(corpus_path: Path = DEFAULT_CORPUS, queries_path: Path = DEFAULT_QUERIES,
             methods: tuple[str, ...] = ("lexical",), builders: dict[str, Builder] | None = None) -> dict[str, Any]:
    """Score each method on the corpus. ``builders`` maps a method name to a builder; ``lexical`` is always known."""
    available: dict[str, Builder] = {"lexical": build_lexical, **(builders or {})}
    unknown = [m for m in methods if m not in available]
    if unknown:
        raise ValueError(f"unknown method(s) {unknown}; available: {', '.join(sorted(available))}")
    corpus, queries = load_jsonl(corpus_path), load_jsonl(queries_path)
    report: dict[str, Any] = {
        "corpus": corpus_path.name, "queries_file": queries_path.name,
        "corpus_fingerprint": fingerprint(corpus_path, queries_path),
        "documents": len(corpus), "queries": len(queries),
        "sqlite_version": sqlite3.sqlite_version, "normalization_version": SEARCH_NORMALIZATION_VERSION,
        "methods": {},
    }
    with tempfile.TemporaryDirectory(prefix="rw-retrieval-") as tmp:
        for method in methods:
            run = available[method](corpus, Path(tmp) / method)
            rows, latencies = [], []
            for q in queries:
                started = time.perf_counter()
                ranked = run(q["query"])
                latencies.append((time.perf_counter() - started) * 1000)
                qrels = {d: int(g) for d, g in q["qrels"].items()}
                rows.append({
                    "query_id": q["query_id"], "lang": q["lang"], "answerable": any(g > 0 for g in qrels.values()),
                    "returned": len(ranked), "ndcg@10": ndcg_at(ranked, qrels, 10),
                    "recall@20": recall_at(ranked, qrels, 20), "mrr@10": mrr_at(ranked, qrels, 10), "top3": ranked[:3],
                })
            langs = sorted({r["lang"] for r in rows})
            report["methods"][method] = {
                "overall": _summary(rows),
                "by_lang": {lang: _summary([r for r in rows if r["lang"] == lang]) for lang in langs},
                "latency_ms": {"p50": round(statistics.median(latencies), 2),
                               "p95": round(sorted(latencies)[max(0, math.ceil(0.95 * len(latencies)) - 1)], 2)},
                "per_query": rows,
            }
    if "lexical" in report["methods"]:
        report.update(search_policy())
    return report


def search_policy() -> dict[str, Any]:
    """The FTS policy version and bm25 item weights a fresh library starts with."""
    with tempfile.TemporaryDirectory(prefix="rw-policy-") as tmp:
        store = LibraryStore(tmp)
        store.schema_version()
        conn = sqlite3.connect(store.db_path)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta WHERE key IN ('fts_policy_version','fts_item_weights')").fetchall())
        finally:
            conn.close()
    return {"fts_policy_version": meta.get("fts_policy_version"), "fts_item_weights": meta.get("fts_item_weights")}


def regressions(report: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Metrics that fell more than ``TOLERANCE`` below the baseline, overall or in any language subset.
    Latency is reported but never gated here: it depends on the machine."""
    problems: list[str] = []
    if report["corpus_fingerprint"] != baseline["corpus_fingerprint"]:
        return [f"corpus fingerprint changed ({baseline['corpus_fingerprint'][:12]} -> {report['corpus_fingerprint'][:12]}); "
                "regenerate the baseline in the same change"]
    for method, base in baseline["methods"].items():
        now = report["methods"].get(method)
        if now is None:
            continue
        scopes = [("overall", now["overall"], base["overall"])]
        scopes += [(f"lang={k}", now["by_lang"].get(k, {}), v) for k, v in base["by_lang"].items()]
        for scope, cur, ref in scopes:
            for key in METRIC_KEYS:
                if key in ref and cur.get(key, 0.0) < ref[key] - TOLERANCE:
                    problems.append(f"{method} {scope} {key}: {cur.get(key, 0.0):.4f} < baseline {ref[key]:.4f}")
    return problems


def strip_volatile(report: dict[str, Any]) -> dict[str, Any]:
    """The report without latencies and SQLite version, for committing as a baseline."""
    out = json.loads(json.dumps(report))
    out.pop("sqlite_version", None)
    for m in out["methods"].values():
        m.pop("latency_ms", None)
    return out


def load_baseline(path: Path = DEFAULT_BASELINE) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


__all__ = [
    "DEFAULT_BASELINE", "DEFAULT_CORPUS", "DEFAULT_QUERIES", "METRIC_KEYS", "TOLERANCE", "build_lexical", "evaluate",
    "fingerprint", "load_baseline", "load_jsonl", "mrr_at", "ndcg_at", "recall_at", "regressions", "search_policy",
    "strip_volatile",
]
