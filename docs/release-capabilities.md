[Back to Documentation](README.md)

# Release Capability Manifest

This manifest separates capabilities currently **published on PyPI (`0.1.5`)** from capabilities **merged on `main`** (queued for the next `release-please` release `0.1.6`) and **planned milestones** (`M4` through `M7`).

## Status Matrix

| Capability | Published (`0.1.5`) | On `main` (Next Release) | Planned (`M4`..`M7`) |
| :--- | :--- | :--- | :--- |
| Instagram Reels/posts, YouTube Shorts, TikTok ingestion | Yes | Yes | - |
| 3-stage extraction (`yt-dlp`, Whisper, Gemini Vision) | Yes | Yes | - |
| CLI, Python SDK, MCP server, Telegram bot, HTTP server, Obsidian plugin, Browser extension | Yes | Yes | - |
| Local semantic search (`sources/.embeddings.sqlite`), review TUI, digests | Yes | Yes | - |
| Optional provider extras (`[groq]`, `[gemini]`, `[local]`, `[semantic]`, `[mcp]`, `[all]`) | No | Yes | - |
| Zero-credential offline demo (`reels-sync demo`) | No | Yes | - |
| Default-on loopback HTTP auth, Host/Origin allowlist, secret redaction | No | Yes | - |
| Unified `process` / `reprocess` vault lock | No | Yes | - |
| Vault user-content preservation (`<!-- reels-wiki:generated:start/end -->`) | No | Yes | - |
| Embedding cache invalidation (`content_hash` + `embed_model`) + FTS5 hybrid search | No | Yes | - |
| SQLite Queue Engine V2 (`sources/.reels_queue.sqlite`, WAL, leases, dead-letter, JSONL export) | No | Yes | - |
| Artifact Schema V2, timestamped `EvidenceSegment`, multimodal extraction modes (`fast`/`balanced`/`deep`/`offline`/`custom`) | No | Yes | - |
| `BaseExtractor` / `BaseProvider` registries & `LocalMediaExtractor` | No | Yes | - |
| Offline 8-category AI benchmark corpus (`benchmarks/`) | No | Yes | - |
| Multi-note `KnowledgeSynthesis` V2, `KnowledgeValidator`, Concept Intelligence Engine | No | No | M4 |
| `reels-wiki Studio` dashboard (SSE), `reels-sync watch`, multi-vault `--profile` | No | No | M5 |
| Ask Your Reels (Hybrid RAG with citations), flashcards, Anki export | No | No | M6 |
| Obsidian Community Store submission, Python plugin entry points, graph export | No | No | M7 |
