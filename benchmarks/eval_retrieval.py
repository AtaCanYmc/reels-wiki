#!/usr/bin/env python3
"""Offline retrieval gate (LB-4): score library search methods on a frozen corpus with graded relevance.

Methods
  lexical  the library's FTS5 search (``reels_wiki.library.search``), the candidate default
  blend    today's vault note search (``reels_wiki.vault.search``) without vectors: the baseline to beat

Metrics per method, overall and per language subset (tr, en, cross): nDCG@10 (gain 2^g - 1), Recall@20 and
MRR@10 over answerable queries; for unanswerable queries the share that returned nothing; p50 and p95
latency. Results carry the corpus fingerprint and the search policy versions so runs can be compared.

The metrics, the corpus and the baseline live in the package (``reels_wiki.library.evaluation`` and
``src/reels_wiki/library/retrieval_eval/``) so the Developer Studio can run the same gate; this script adds the
vault ``blend`` method and the command line. Vector methods and fusion are not evaluated here: they need a model
download and run as a manual job once LB-5 exists. Usage:

    python benchmarks/eval_retrieval.py                      # print JSON
    python benchmarks/eval_retrieval.py --output report.json
    python benchmarks/eval_retrieval.py --check src/reels_wiki/library/retrieval_eval/baseline_v1.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from reels_wiki.library.evaluation import (  # noqa: E402
    DEFAULT_BASELINE,
    DEFAULT_CORPUS,
    DEFAULT_QUERIES,
    METRIC_KEYS,
    TOLERANCE,
    build_lexical,
    fingerprint,
    mrr_at,
    ndcg_at,
    recall_at,
    regressions,
    strip_volatile,
)
from reels_wiki.library.evaluation import evaluate as _evaluate  # noqa: E402
from reels_wiki.library.evaluation import load_jsonl as _load  # noqa: E402
from reels_wiki.vault.search import search_vault  # noqa: E402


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


def evaluate(corpus_path: Path = DEFAULT_CORPUS, queries_path: Path = DEFAULT_QUERIES,
             methods: tuple[str, ...] = ("lexical", "blend")) -> dict[str, Any]:
    """Score ``lexical`` (library) and ``blend`` (vault notes, the baseline to beat) on the frozen corpus."""
    return _evaluate(corpus_path, queries_path, methods, builders={"blend": build_blend})


__all__ = [
    "DEFAULT_BASELINE", "DEFAULT_CORPUS", "DEFAULT_QUERIES", "METRIC_KEYS", "TOLERANCE", "build_blend", "build_lexical",
    "evaluate", "fingerprint", "mrr_at", "ndcg_at", "recall_at", "regressions", "strip_volatile", "_load",
]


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
