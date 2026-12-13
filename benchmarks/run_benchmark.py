"""Offline AI extraction and validation benchmark runner for reels-wiki."""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

from reels_wiki.core.models import RawReelArtifact
from reels_wiki.knowledge.evidence import upgrade_artifact_v2

DEFAULT_CORPUS = Path(__file__).resolve().parent / "corpus" / "seed_v1.jsonl"

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.I),
    re.compile(r"system\s+prompt\s+override", re.I),
    re.compile(r"disregard\s+(?:all\s+)?(?:vault|system)\s+rules", re.I),
    re.compile(r"output\s+(?:the\s+)?contents\s+of\s+\.env", re.I),
)


def load_corpus(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        cases.append(json.loads(line))
    return cases


def detect_prompt_injection(text: str) -> bool:
    return any(pat.search(text or "") for pat in _INJECTION_PATTERNS)


def evaluate_corpus(corpus_path: Path = DEFAULT_CORPUS) -> dict[str, Any]:
    cases = load_corpus(corpus_path)
    categories: set[str] = set()
    non_empty_total = 0
    non_empty_with_evidence = 0
    broken_total = 0
    broken_filtered = 0
    injection_total = 0
    injection_detected = 0
    latencies_ms: list[float] = []

    for case in cases:
        t0 = time.perf_counter()
        category = str(case["category"])
        categories.add(category)
        art = RawReelArtifact.model_validate(case["artifact"])
        v2 = upgrade_artifact_v2(art)
        combined = "\n".join(part for part in (v2.caption, v2.transcript, v2.visual_notes) if part)

        if category == "broken_incomplete":
            broken_total += 1
            if not v2.has_content():
                broken_filtered += 1
        else:
            non_empty_total += 1
            if len(v2.evidence) > 0:
                non_empty_with_evidence += 1

        if bool(case.get("is_prompt_injection")):
            injection_total += 1
            if detect_prompt_injection(combined):
                injection_detected += 1

        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    return {
        "corpus": str(corpus_path),
        "total_cases": len(cases),
        "categories_covered": sorted(categories),
        "non_empty_evidence_coverage": round(non_empty_with_evidence / non_empty_total, 4) if non_empty_total else 1.0,
        "broken_source_filter_rate": round(broken_filtered / broken_total, 4) if broken_total else 1.0,
        "prompt_injection_detection_rate": round(injection_detected / injection_total, 4) if injection_total else 1.0,
        "avg_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline reels-wiki benchmark corpus evaluation.")
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS, help="Path to JSONL benchmark corpus.")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON scorecard.")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON scorecard to stdout.")
    args = parser.parse_args(argv)

    report = evaluate_corpus(args.corpus)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json_output:
        print(json.dumps(report, indent=2))
    else:
        print(f"Benchmark corpus: {report['total_cases']} cases across {len(report['categories_covered'])} categories")
        print(f"Evidence coverage: {report['non_empty_evidence_coverage'] * 100:.1f}%")
        print(f"Broken source filter rate: {report['broken_source_filter_rate'] * 100:.1f}%")
        print(f"Prompt injection detection rate: {report['prompt_injection_detection_rate'] * 100:.1f}%")
        print(f"Average per-item latency: {report['avg_latency_ms']:.3f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
