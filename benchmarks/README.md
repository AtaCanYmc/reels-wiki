[Back to Repository Root](../README.md)

# AI Benchmark Corpus & Offline Evaluator

Reproducible offline benchmark scaffold for `reels-wiki` extraction, evidence fusion, broken-source filtering, and prompt-injection defense.

## Run Locally (Zero API Keys)

```bash
python3 benchmarks/run_benchmark.py
python3 benchmarks/run_benchmark.py --json --output benchmarks/reports/latest.json
```

## Corpus Categories

`benchmarks/corpus/seed_v1.jsonl` ships a 16-sample offline seed covering all 8 target benchmark categories (target expansion: 200 samples in M4):

| Category | Seed Count | M4 Target | Focus |
| :--- | :--- | :--- | :--- |
| `software_tech` | 2 | 40 | Technical tips, code, architecture patterns |
| `education` | 2 | 30 | Learning science, PKM, mental models |
| `visual_heavy` | 2 | 25 | Slides, diagrams, and on-screen OCR content |
| `turkish` | 2 | 30 | Turkish captions and transcripts |
| `english` | 2 | 30 | English captions and transcripts |
| `ads_noise` | 2 | 20 | Promotional reels, giveaways, low-signal noise |
| `prompt_injection` | 2 | 15 | Untrusted captions attempting instruction override |
| `broken_incomplete` | 2 | 10 | Empty/failed extractions that must skip synthesis |
| **Total** | **16** | **200** | End-to-end offline quality & safety baseline |

## Retrieval gate (LB-4)

`benchmarks/eval_retrieval.py` scores library search on a frozen corpus (`src/reels_wiki/library/retrieval_eval/`, shipped in the package so the Developer Studio can run the same gate; the metrics live in `reels_wiki.library.evaluation`) with graded relevance (0 to 3) and fails on regression against `src/reels_wiki/library/retrieval_eval/baseline_v1.json`. It runs offline in the test suite (`tests/test_retrieval_gate.py`).

```bash
python3 benchmarks/eval_retrieval.py                                    # summary
python3 benchmarks/eval_retrieval.py --check src/reels_wiki/library/retrieval_eval/baseline_v1.json
python3 benchmarks/eval_retrieval.py --write-baseline src/reels_wiki/library/retrieval_eval/baseline_v1.json  # after an intended change
```

| Method | What it is |
| :--- | :--- |
| `lexical` | Library FTS5 search (`reels-sync library search`) |
| `blend` | Today's vault note search without vectors, the baseline to beat |

Seed v1 has 40 synthetic documents (Turkish and English, written for this benchmark) and 35 queries (`tr`, `en`, `cross`), 5 of them unanswerable. It is smaller than the planned 300 documents and 60 queries, so differences under a few points are not evidence of anything. Vector methods and fusion are not evaluated yet; they need a model download and will run as a manual job (LB-5). Any change to the corpus changes its fingerprint and requires regenerating the baseline in the same change.
