"""LB-4: the offline retrieval gate is deterministic and fails on regressions against the stored baseline."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "src" / "reels_wiki" / "library" / "retrieval_eval" / "baseline_v1.json"
_spec = importlib.util.spec_from_file_location("eval_retrieval", ROOT / "benchmarks" / "eval_retrieval.py")
assert _spec and _spec.loader
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)


@pytest.fixture(scope="module")
def report() -> dict:
    return ev.evaluate()


def test_metrics_match_reference_values() -> None:
    perfect = {"a": 3, "b": 2}
    assert ev.ndcg_at(["a", "b"], perfect, 10) == pytest.approx(1.0)
    assert ev.ndcg_at(["b", "a"], perfect, 10) == pytest.approx((3 + 7 / 1.5849625) / (7 + 3 / 1.5849625), rel=1e-6)
    assert ev.recall_at(["x", "a"], perfect, 20) == 0.5
    assert ev.mrr_at(["x", "b"], perfect, 10) == 0.5 and ev.mrr_at(["x"], perfect, 10) == 0.0


def test_corpus_meets_seed_shape() -> None:
    queries = ev._load(ev.DEFAULT_QUERIES)
    unanswerable = [q for q in queries if not any(g > 0 for g in q["qrels"].values())]
    assert {q["lang"] for q in queries} == {"tr", "en", "cross"}
    assert 0.10 <= len(unanswerable) / len(queries) <= 0.20
    corpus_ids = {d["doc_id"] for d in ev._load(ev.DEFAULT_CORPUS)}
    assert all(set(q["qrels"]) <= corpus_ids for q in queries)


def test_reruns_agree_to_three_decimals(report: dict) -> None:
    again = ev.evaluate()
    for method in report["methods"]:
        for key in ev.METRIC_KEYS:
            assert round(report["methods"][method]["overall"][key], 3) == round(again["methods"][method]["overall"][key], 3)


def test_no_regression_against_baseline(report: dict) -> None:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert ev.regressions(report, baseline) == []
    assert report["fts_policy_version"] == baseline["fts_policy_version"]


def test_a_regression_is_reported(report: dict) -> None:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    worse = json.loads(json.dumps(report))
    worse["methods"]["lexical"]["by_lang"]["tr"]["ndcg@10"] -= 0.05
    problems = ev.regressions(worse, baseline)
    assert problems and "lexical lang=tr ndcg@10" in problems[0]
    changed = dict(baseline, corpus_fingerprint="0" * 64)
    assert "fingerprint changed" in ev.regressions(report, changed)[0]


def test_unanswerable_queries_return_nothing_lexically(report: dict) -> None:
    assert report["methods"]["lexical"]["overall"]["unanswerable_empty"] == 1.0
