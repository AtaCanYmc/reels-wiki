#!/usr/bin/env python3
"""Offline retrieval gate (LB-4): score library search methods on a frozen corpus with graded relevance.

Methods
  lexical  the library's FTS5 search (``reels_wiki.library.search``), the candidate default
  blend    today's vault note search (``reels_wiki.vault.search``) without vectors: the baseline to beat

Metrics per method, overall and per language subset (tr, en, cross): nDCG@10 (gain 2^g - 1), Recall@20 and
MRR@10 over answerable queries; for unanswerable queries the share that returned nothing; p50 and p95
latency. Results carry the corpus fingerprint and the search policy versions so runs can be compared.

Vector methods and fusion are not evaluated here: they need a model download and run as a manual job
once LB-5 exists. Usage:

    python benchmarks/eval_retrieval.py                      # print JSON
    python benchmarks/eval_retrieval.py --output report.json
    python benchmarks/eval_retrieval.py --check benchmarks/retrieval/baseline_v1.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
DEFAULT_CORPUS = ROOT / "retrieval" / "corpus_v1.jsonl"
DEFAULT_QUERIES = ROOT / "retrieval" / "queries_v1.jsonl"
METRIC_KEYS = ("ndcg@10", "recall@20", "mrr@10", "unanswerable_empty")
TOLERANCE = 0.001

sys.path.insert(0, str(ROOT.parent / "src"))

from reels_wiki.core.models import EvidenceSegment, RawReelArtifact  # noqa: E402
from reels_wiki.core.text import SEARCH_NORMALIZATION_VERSION  # noqa: E402
from reels_wiki.library.search import search as library_search  # noqa: E402
from reels_wiki.library.store import LibraryStore  # noqa: E402
from reels_wiki.vault.search import search_vault  # noqa: E402


def _load(path: Path) -> list[dict[str, Any]]:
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


def build_lexical(corpus: list[dict[str, Any]], workdir: Path) -> Callable[[str], list[str]]:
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


def build_blend(corpus: list[dict[str, Any]], workdir: Path) -> Callable[[str], list[str]]:
    vault = workdir / "vault"
    (vault / "notes").mkdir(parents=True)
    for doc in corpus:
        body = f"---\ntitle: {json.dumps(doc['title'], ensure_ascii=False)}\n---\n\n{doc['caption']}\n\n{doc.get('transcript', '')}\n"
        (vault / "notes" / f"{doc['doc_id']}.md").write_text(body, encoding="utf-8")
    search_vault(vault, "warmup", limit=1)  # build the index outside the timed runs

    def run(query: str) -> list[str]:
        return [Path(m["path"]).stem for m in search_vault(vault, query, limit=20)["matches"]]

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
             methods: tuple[str, ...] = ("lexical", "blend")) -> dict[str, Any]:
    corpus, queries = _load(corpus_path), _load(queries_path)
    report: dict[str, Any] = {
        "corpus": corpus_path.name, "queries_file": queries_path.name,
        "corpus_fingerprint": fingerprint(corpus_path, queries_path),
        "documents": len(corpus), "queries": len(queries),
        "sqlite_version": sqlite3.sqlite_version, "normalization_version": SEARCH_NORMALIZATION_VERSION,
        "methods": {},
    }
    builders = {"lexical": build_lexical, "blend": build_blend}
    with tempfile.TemporaryDirectory(prefix="rw-retrieval-") as tmp:
        for method in methods:
            run = builders[method](corpus, Path(tmp) / method)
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
        store_meta = _policy(corpus)
        report.update(store_meta)
    return report


def _policy(corpus: list[dict[str, Any]]) -> dict[str, Any]:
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    ap.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    ap.add_argument("--output", type=Path)
    ap.add_argument("--check", type=Path, help="Baseline JSON; exit 1 if any metric regressed.")
    ap.add_argument("--write-baseline", type=Path, help="Write the report without volatile fields as a new baseline.")
    args = ap.parse_args(argv)
    report = evaluate(args.corpus, args.queries)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    if args.write_baseline:
        args.write_baseline.write_text(json.dumps(strip_volatile(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {m: {**v["overall"], "latency_ms": v["latency_ms"]} for m, v in report["methods"].items()}
    print(json.dumps({"corpus_fingerprint": report["corpus_fingerprint"][:16], "summary": summary}, indent=2))
    if args.check:
        problems = regressions(report, json.loads(args.check.read_text(encoding="utf-8")))
        for p in problems:
            print(f"REGRESSION: {p}", file=sys.stderr)
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
