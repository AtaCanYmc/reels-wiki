from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from reels_wiki.core.models import RawReelArtifact

REPO_ROOT = Path(__file__).resolve().parent.parent
_BENCH_SCRIPT = REPO_ROOT / "benchmarks" / "run_benchmark.py"
_SPEC = importlib.util.spec_from_file_location("run_benchmark", _BENCH_SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_BENCH = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_BENCH)
DEFAULT_CORPUS = _BENCH.DEFAULT_CORPUS
evaluate_corpus = _BENCH.evaluate_corpus
load_corpus = _BENCH.load_corpus
REQUIRED_CATEGORIES = {
    "software_tech",
    "education",
    "visual_heavy",
    "turkish",
    "english",
    "ads_noise",
    "prompt_injection",
    "broken_incomplete",
}


def test_benchmark_corpus_schema_and_categories() -> None:
    cases = load_corpus(DEFAULT_CORPUS)
    assert len(cases) >= 16
    categories = {c["category"] for c in cases}
    assert REQUIRED_CATEGORIES.issubset(categories)
    for case in cases:
        art = RawReelArtifact.model_validate(case["artifact"])
        assert art.shortcode


def test_benchmark_evaluator_end_to_end_and_cli_report(tmp_path: Path) -> None:
    report = evaluate_corpus(DEFAULT_CORPUS)
    assert report["total_cases"] >= 16
    assert set(report["categories_covered"]) >= REQUIRED_CATEGORIES
    assert report["non_empty_evidence_coverage"] == 1.0
    assert report["broken_source_filter_rate"] == 1.0
    assert report["prompt_injection_detection_rate"] == 1.0

    out_json = tmp_path / "scorecard.json"
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "benchmarks" / "run_benchmark.py"), "--json", "--output", str(out_json)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_report = json.loads(proc.stdout)
    assert cli_report["total_cases"] == report["total_cases"]
    assert out_json.is_file()
    assert json.loads(out_json.read_text(encoding="utf-8"))["prompt_injection_detection_rate"] == 1.0


def test_readme_quickstart_redesign_essentials() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "reels-sync demo" in readme
    assert "reels-wiki[all]" in readme
    assert "benchmarks/README.md" in readme
    assert "<!-- reels-wiki:generated:start -->" in readme
