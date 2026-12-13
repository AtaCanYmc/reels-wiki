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
