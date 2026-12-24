# Changelog

For frozen v1 schemas (`config.yaml`, `sources/reels/<shortcode>.json`, `inbox/reels-queue.jsonl`, `reels_wiki.__all__`), deprecation notices, and upgrade/rollback procedures, see [Migration & Backward-Compatibility Policy](docs/migration.md).

## [0.1.6](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.5...v0.1.6) (2026-12-24)


### Features

* add dashboard endpoint and HTML for local server interface ([eb29a92](https://github.com/AtaCanYmc/reels-wiki/commit/eb29a92509c48001dd4b02026054f6d674ca203d))
* add local dashboard, homebrew-tap dispatch, dependabot auto-merge, and doc fixes ([9b6868b](https://github.com/AtaCanYmc/reels-wiki/commit/9b6868bbc74b86a6af73c697d665b5bab476a45c))
* **ai:** provider-independent BYOK layer with per-task routing, adapters and provider manager API ([22a8da4](https://github.com/AtaCanYmc/reels-wiki/commit/22a8da46928b8f86326c9f4e50360f895a1dfa6b))
* **api:** versioned read API and read-only MCP by default (AR-7) ([89590f8](https://github.com/AtaCanYmc/reels-wiki/commit/89590f87bd4d6d5463950b7572c62bdc6d7fc574))
* **artifacts:** Artifact V3 read-upgrade with deterministic evidence ids (AR-3) ([94bc494](https://github.com/AtaCanYmc/reels-wiki/commit/94bc4944842df8507b66c6b93df8948469d2054a))
* **benchmarks:** add offline 8-category AI benchmark corpus scaffold and evaluator ([4bc6c06](https://github.com/AtaCanYmc/reels-wiki/commit/4bc6c06a57bdeed06497255b53be82cc648ef512))
* evidence-id extraction, library search and retrieval gate (KN-1, LB-3, KN-2, LB-4) ([6667b49](https://github.com/AtaCanYmc/reels-wiki/commit/6667b49a8402385d45f1dd2aff9cff106b8beb5b))
* exporter interface, /v1 read API, read-only MCP and vault-optional processing (AR-6, AR-7, step 12) ([d43c054](https://github.com/AtaCanYmc/reels-wiki/commit/d43c0541890b574b84f35ac79efde37dfcc377e4))
* **extraction:** add Artifact Schema V2, EvidenceSegment contract, multimodal modes, and extractor/provider registries ([6209ea4](https://github.com/AtaCanYmc/reels-wiki/commit/6209ea499e10f88765ff6adfbbe11380cb38e614))
* **extraction:** per-frame vision evidence with decoder timestamps (EV-3) ([dae6055](https://github.com/AtaCanYmc/reels-wiki/commit/dae6055a849b1a0d858fb955c426d55b46746adb))
* **knowledge:** evidence-id extraction contract with validation and review rules (KN-1) ([8becb78](https://github.com/AtaCanYmc/reels-wiki/commit/8becb78aa785be2fe33f3a82db482571ffa6c454))
* **knowledge:** number, time and URL support guards (KN-2) ([079de90](https://github.com/AtaCanYmc/reels-wiki/commit/079de9057f623fb8230980735a4abfe847edb8c7))
* library_path, egress guard and timed evidence (AR-1, SE-1, EV-1) ([#21](https://github.com/AtaCanYmc/reels-wiki/issues/21)) ([788d5ee](https://github.com/AtaCanYmc/reels-wiki/commit/788d5ee712a5a770e9b21c7ea8bafdc09743936f))
* **library:** FTS5 lexical search over items and evidence (LB-3) ([2e67c4b](https://github.com/AtaCanYmc/reels-wiki/commit/2e67c4bfe06e7508ab4018e1d9e9ec7cc4a0e16f))
* **library:** local library database, vault backfill and consistency check (LB-1, LB-2, Q-4) ([f6459ee](https://github.com/AtaCanYmc/reels-wiki/commit/f6459eecbc13666d22267ea5b235de9c4ce2d8ee))
* process without a vault into the library; init defaults to library-only (migration step 12) ([9e6438d](https://github.com/AtaCanYmc/reels-wiki/commit/9e6438dd2047e28553e3c288c918e2a413465f97))
* provider-independent BYOK AI layer (adapters, per-task routing, Studio + wizard) ([f6c2c90](https://github.com/AtaCanYmc/reels-wiki/commit/f6c2c90bd4fa0b50ffbeae8baa9f96f30359e141))
* **queue:** fenced leases, heartbeats and retry scheduling (Q-1 to Q-3, AR-2) ([7790b00](https://github.com/AtaCanYmc/reels-wiki/commit/7790b0081e8c84e76865a5ce463f215aea60aaf1))
* **queue:** fenced leases, heartbeats and retry scheduling behind queue.fencing ([1a163a7](https://github.com/AtaCanYmc/reels-wiki/commit/1a163a79216dd911c3508566da68300db5af54df))
* **search:** offline retrieval gate and lexical search fixes it found (LB-4) ([160092d](https://github.com/AtaCanYmc/reels-wiki/commit/160092db5d01a88c3d7309ae4fc85b788735b15d))
* **storage:** add SQLite Queue Engine V2 with WAL, worker leases, and lossless JSONL migration ([d64029c](https://github.com/AtaCanYmc/reels-wiki/commit/d64029cdf1b61db7861c2491b6d373b8649677d4))
* **studio:** AI providers panel, Setup Wizard "Other provider" choice and BYOK docs ([d9d4870](https://github.com/AtaCanYmc/reels-wiki/commit/d9d487007c0d1d3a97368d32fde7212283653bc1))
* **studio:** capture, background tasks and epoch-checked requeue (S4) ([a152b42](https://github.com/AtaCanYmc/reels-wiki/commit/a152b4295264b4b476c5d788e6c7ec46d5de0907))
* **studio:** capture, background tasks and safe requeue (S4) ([dd9f854](https://github.com/AtaCanYmc/reels-wiki/commit/dd9f854fd1fcc57974aad3d5f826ff379bb44212))
* **studio:** clearer pages, actionable errors and copyable CLI/API help ([d9d4d1c](https://github.com/AtaCanYmc/reels-wiki/commit/d9d4d1cadad31f6edbda234f7a3dc1c36d21d042))
* **studio:** clearer pages, actionable errors and copyable CLI/API help ([5e39cdf](https://github.com/AtaCanYmc/reels-wiki/commit/5e39cdffc185a97226eb7a12aff24c0ab8e5e9ac))
* **studio:** Configuration & Environment Manager ([5655009](https://github.com/AtaCanYmc/reels-wiki/commit/56550091d47349b85b1e35a866d19b0f1bb3e77c))
* **studio:** configuration manager backend and /v1/config routes ([d91016b](https://github.com/AtaCanYmc/reels-wiki/commit/d91016ba4688f36945a21fdb4c9937df0c76ad84))
* **studio:** Configuration page with visual and raw editors, keys, environment and history ([c27276b](https://github.com/AtaCanYmc/reels-wiki/commit/c27276bceddd13709efc93f3925278310ff0a8a2))
* **studio:** Developer Studio shell with read-only system diagnostics (S0) ([a78de8b](https://github.com/AtaCanYmc/reels-wiki/commit/a78de8b522daf9558ce064f4508924743b55d75f))
* **studio:** Developer Studio shell with read-only system diagnostics (S0) ([dcc4e86](https://github.com/AtaCanYmc/reels-wiki/commit/dcc4e86ffd309d5d9f4e9056c2fa5d4002253640))
* **studio:** Evidence Inspector with run detail and evidence tracing (S2) ([e03625a](https://github.com/AtaCanYmc/reels-wiki/commit/e03625a252aa34d9c34898e5317e80f58d1361c0))
* **studio:** Evidence Inspector with run detail and evidence tracing (S2) ([a5d9066](https://github.com/AtaCanYmc/reels-wiki/commit/a5d90660376d2d5b031e0025f4b367b3648292fb))
* **studio:** first-run setup wizard ([347ae96](https://github.com/AtaCanYmc/reels-wiki/commit/347ae962f1094d7466c5e1f67b5d07d3d9e881df))
* **studio:** first-run setup wizard ([23cfaf1](https://github.com/AtaCanYmc/reels-wiki/commit/23cfaf1ede38701f0b27efb13cf41a6ec4687279))
* **studio:** Knowledge Review with history and stale-write protection (S5) ([2acda80](https://github.com/AtaCanYmc/reels-wiki/commit/2acda80f195146d60093c9c76638b038849a3a93))
* **studio:** Knowledge Review with history and stale-write protection (S5) ([8eb06f4](https://github.com/AtaCanYmc/reels-wiki/commit/8eb06f4c3511cd3ef76ea057b676b9f76afeaecf))
* **studio:** mock mode and sandbox (S3) ([818e621](https://github.com/AtaCanYmc/reels-wiki/commit/818e6214fd9171fcea5f3d24867c7eadd40a2172))
* **studio:** mock mode with fixture extraction, mock provider, offline guard and sandbox (S3) ([e6da633](https://github.com/AtaCanYmc/reels-wiki/commit/e6da63339d9c97cac2d9525e4c282a5ed070778b))
* **studio:** read-only Queue Inspector with lease state and job events (S1) ([21f1453](https://github.com/AtaCanYmc/reels-wiki/commit/21f14534391494170ccc6240cbb06dfe87a2372d))
* **studio:** read-only Queue Inspector with lease state and job events (S1) ([0853edb](https://github.com/AtaCanYmc/reels-wiki/commit/0853edbb50a15464e304c02d673674f887445d25))
* **studio:** run metrics, stage timings and configurable cost (S8) ([2c5ea71](https://github.com/AtaCanYmc/reels-wiki/commit/2c5ea7199c5e2c5a00d6989078f7e479432d5219))
* **studio:** run metrics, stage timings and configurable cost (S8) ([a930b66](https://github.com/AtaCanYmc/reels-wiki/commit/a930b667490c894e83c58a31d791b9dec432fe0d))
* **studio:** sandbox fault and lease injection (S7) ([aeb2c1f](https://github.com/AtaCanYmc/reels-wiki/commit/aeb2c1f012025669f94a5735906b1743658e2c4b))
* **studio:** sandbox fault and lease injection (S7) ([e5cf11d](https://github.com/AtaCanYmc/reels-wiki/commit/e5cf11d667cfcd1810ab988a873212803017ca2a))
* **studio:** Search Workbench with query explain and in-app retrieval gate (S6) ([3c1a963](https://github.com/AtaCanYmc/reels-wiki/commit/3c1a96370292dc0dbffb72e3137f43abba880b4a))
* **studio:** Search Workbench with query explain and in-app retrieval gate (S6) ([fbbe60b](https://github.com/AtaCanYmc/reels-wiki/commit/fbbe60baf4fcb84c2e44f86c8c3b2f04232bf389))
* timed frame evidence, Artifact V3 and the library database (EV-3, AR-3, LB-1, LB-2, Q-4) ([ba15e9c](https://github.com/AtaCanYmc/reels-wiki/commit/ba15e9c1ab930f4266749e8ff6fca7544b3b9680))


### Bug Fixes

* **ci:** skip POSIX 0o600 chmod assertion on Windows in test_cli_init_creates_config_and_env ([08dfe56](https://github.com/AtaCanYmc/reels-wiki/commit/08dfe56223c97232dfc3623418c63e8eb36d9236))
* **http:** validate and sanitize CORS Origin header ([0091f57](https://github.com/AtaCanYmc/reels-wiki/commit/0091f57fcb5e5c2078e6a83a8161beefdb60c9a6))
* **security:** guard Studio folder probe before building a path ([2a60a22](https://github.com/AtaCanYmc/reels-wiki/commit/2a60a22ee6681248d2e0f8cfabbe629b70b9b2d6))
* **security:** guard Studio folder probe before building a path (CodeQL alert 11) ([528b799](https://github.com/AtaCanYmc/reels-wiki/commit/528b799a71050186d8a46488e3e3073854da452a))
* **security:** resolve CodeQL ReDoS and path-injection alerts ([46da33e](https://github.com/AtaCanYmc/reels-wiki/commit/46da33eaf1282091dae023fdefab76e55b58af23))
* **security:** resolve CodeQL ReDoS and path-injection alerts ([d51d286](https://github.com/AtaCanYmc/reels-wiki/commit/d51d28656a83237df300248d0aac9878c58103ac))
* **studio:** close the AI providers panel so Diagnostics and Configuration render ([11004ed](https://github.com/AtaCanYmc/reels-wiki/commit/11004ed564f94562700ba6b2f35e052b6eb894f6))
* **studio:** dispatch panels through a Map so address-bar names can't reach prototype methods ([4315e44](https://github.com/AtaCanYmc/reels-wiki/commit/4315e447a9021faca32d534dcbbbf7b71161d7c2))
* **studio:** restore missing &lt;/section&gt; so Diagnostics and Configuration render ([25d5a72](https://github.com/AtaCanYmc/reels-wiki/commit/25d5a721bb070efe8b1ae1db1b45c6140407eede))
* update references from reels-secretary to reels-wiki and enhance documentation ([22573cf](https://github.com/AtaCanYmc/reels-wiki/commit/22573cf1af4ffa52ed9d2924aee44a6e8114cc80))


### Performance Improvements

* **library:** batch backfill commits and check the schema once per store ([fda4250](https://github.com/AtaCanYmc/reels-wiki/commit/fda42507ea1070900385f345aa939d2a245e7b1c))


### Code Refactoring

* **export:** write notes through a NoteExporter interface (AR-6) ([46b02b3](https://github.com/AtaCanYmc/reels-wiki/commit/46b02b32c597742939e8d76318e4aaab8febf457))


### Documentation

* add AGENTS.md for project overview and command instructions ([47d3547](https://github.com/AtaCanYmc/reels-wiki/commit/47d35478340db38a4a0816e56ec76b6fa4b0037b))
* add Chrome Web Store link to docs and website ([d7a73f6](https://github.com/AtaCanYmc/reels-wiki/commit/d7a73f6ad326c669387a55dfbbb7daabb6b8db6d))
* add CLAUDE.md and refresh AGENTS.md queue notes ([c412afc](https://github.com/AtaCanYmc/reels-wiki/commit/c412afc28b463b9c82b44a6f4adf321a5bcfdd1a))
* add CLAUDE.md and refresh AGENTS.md queue notes ([3064669](https://github.com/AtaCanYmc/reels-wiki/commit/306466970de01cc666c2cdde79521b02db1725e5))
* cover library search, knowledge contract, /v1 API, read-only MCP and the Developer Studio ([72dbe37](https://github.com/AtaCanYmc/reels-wiki/commit/72dbe3771fb5aa93e4302e711d8bc8a662895c42))
* document four-layer architecture, library_path, opt-in fencing, timed evidence, Artifact V3 and library commands ([684f3fe](https://github.com/AtaCanYmc/reels-wiki/commit/684f3fedf03950aedb6ac255d070ac1faff3f0ec))
* four-layer architecture, library_path, opt-in fencing, timed evidence, Artifact V3 and library commands ([09f4c4e](https://github.com/AtaCanYmc/reels-wiki/commit/09f4c4efd68e257a295e446fcdfd9f9735588a0a))
* library search, knowledge contract, /v1 API, read-only MCP and the Developer Studio ([53c00c8](https://github.com/AtaCanYmc/reels-wiki/commit/53c00c83a07c1267cec961caf5542dafbc02b8db))
* **readme:** redesign 60-second quickstart and mark Sprint 1 backlog complete ([e242851](https://github.com/AtaCanYmc/reels-wiki/commit/e242851e5df652ecf0755387fba07b7357ec3aec))
* **roadmap:** add DX and UX tracks and refresh status to 46da33e ([#46](https://github.com/AtaCanYmc/reels-wiki/issues/46)) ([aaccfa5](https://github.com/AtaCanYmc/reels-wiki/commit/aaccfa541900dbb738883f587a6e32e798963d40))
* **roadmap:** update product direction, milestone overview, and implementation status ([07606bc](https://github.com/AtaCanYmc/reels-wiki/commit/07606bca77beb7369d7d14cc17647673930fdcca))
* **site:** redesign GitHub Pages as a premium, honest product page ([865df57](https://github.com/AtaCanYmc/reels-wiki/commit/865df574aae906de9ac08b8b5d0f515e450c38bd))
* **site:** redesign GitHub Pages as a premium, honest product page ([dc465ee](https://github.com/AtaCanYmc/reels-wiki/commit/dc465eee6d2ac42dbc776ae2c6fa8f75719d0245))
* vault-less example now covers process and reprocess ([1ae1b2c](https://github.com/AtaCanYmc/reels-wiki/commit/1ae1b2cbf4d395e4ec6a1bd195e47ec739458b3f))
* withdraw unverified claims, drop JSONL-primary wording, reposition Obsidian as optional ([cf074fe](https://github.com/AtaCanYmc/reels-wiki/commit/cf074fe5e308c1e4e7406dc9df7120f56c4fc22d))

## [0.1.5](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.4...v0.1.5) (2026-11-26)


### Features

* add build target for generating Safari Web Extension and update documentation ([a391826](https://github.com/AtaCanYmc/reels-wiki/commit/a3918266ae6326c5a0614aca53c6dbf91671d482))
* add HTTP endpoint tests for health check, stats, and ingesting social media content ([0a82945](https://github.com/AtaCanYmc/reels-wiki/commit/0a82945498dde50fbab5723f3ceb48c8efeba3cb))
* add HTTP endpoints for listing queue items and searching vault notes ([956796c](https://github.com/AtaCanYmc/reels-wiki/commit/956796cb3f0f060281aa67b4545cebfca3a3dd2c))
* add instructions for converting extension to Safari Web Extension using Xcode ([9e4c489](https://github.com/AtaCanYmc/reels-wiki/commit/9e4c489552101bb58ccb8d909d1deb829dd78192))
* add Obsidian Community Plugin Store submission details to roadmap ([1cfed8e](https://github.com/AtaCanYmc/reels-wiki/commit/1cfed8e55a784108586e0a791dba5071f01af26c))
* add process queue endpoint with dry run capability and HTTP access logging ([6bec390](https://github.com/AtaCanYmc/reels-wiki/commit/6bec3908e01d4ed1a4906ea7b5767f1c7da72911))
* add zero-cost hosting and tunneling patterns to deployment documentation ([99714ba](https://github.com/AtaCanYmc/reels-wiki/commit/99714ba0f458bd98be189dc93c49d038e4818647))
* enhance CLI setup wizard with additional configuration options and improve HTTP server shutdown message ([15061e7](https://github.com/AtaCanYmc/reels-wiki/commit/15061e7a4c8b26aec3fda19acee5c329a46764eb))
* update CLI and documentation for enhanced HTTP server with 8 endpoints and improved initialization process ([acc2b87](https://github.com/AtaCanYmc/reels-wiki/commit/acc2b878669e3a87c3b39c0fd8fc0de5c289c141))
* update README with additional badges for PyPI downloads, website, Obsidian plugin, browser extension, MCP server, Ruff, mypy, and API tests ([21ba412](https://github.com/AtaCanYmc/reels-wiki/commit/21ba41272ae492696da1a63a1a4f7188a213a647))

## [0.1.4](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.3...v0.1.4) (2026-11-26)


### Features

* add architecture diagram SVG and update references in HTML and README ([762cce4](https://github.com/AtaCanYmc/reels-wiki/commit/762cce4bd8df7892605bce8380c83c734e3e87d0))
* add documentation section with guides and references; update index and sitemap ([40f99ce](https://github.com/AtaCanYmc/reels-wiki/commit/40f99ce6cc41d3bd26c79a99980d1b4808a8da4e))
* add interactive review command for inbox notes; implement tagging and promotion actions ([b1d3eda](https://github.com/AtaCanYmc/reels-wiki/commit/b1d3eda1b0b76de5ec7d070a0b7a8f4d7545e899))
* add language selection feature; implement i18n support and update navigation links ([0d1ee9f](https://github.com/AtaCanYmc/reels-wiki/commit/0d1ee9f76b216108d51c2559a4d5aab253c54d8f))
* add privacy policy and Chrome Web Store submission documentation for reels-wiki Capture ([dde0f59](https://github.com/AtaCanYmc/reels-wiki/commit/dde0f5914a2c05cb917fe4d98369e04db0a9a9ec))
* add support for YouTube Shorts and TikTok URLs; implement weekly digest generation ([c16fa3c](https://github.com/AtaCanYmc/reels-wiki/commit/c16fa3c998d93f0b6d2720a91afd54745beeaca4))
* enhance architecture documentation for multi-platform URL normalization; update CLI commands and configuration details ([218c003](https://github.com/AtaCanYmc/reels-wiki/commit/218c003450b39693117163c0fbe3bf55817aebd6))
* enhance example walkthrough and documentation for YouTube Shorts and TikTok support; update normalization and enqueue logic ([6542100](https://github.com/AtaCanYmc/reels-wiki/commit/65421002a0108a67e04dee83ebe1d91f11cb1507))
* enhance Makefile with new commands for local server, Docker processes, and site validation ([bf0119a](https://github.com/AtaCanYmc/reels-wiki/commit/bf0119aad918cf11a6ee4bdff3c5f4e64ddf87c4))
* enhance search and curation features; add local hybrid search, interactive inbox review, and update documentation ([9e00c39](https://github.com/AtaCanYmc/reels-wiki/commit/9e00c39a728f7c0d9ab1b8602d7aae29742da969))
* enhance share URL resolution to safely handle redirects and reject offhost URLs ([dd6f97a](https://github.com/AtaCanYmc/reels-wiki/commit/dd6f97af4641cc1105e181b648f5f959fc39c7c4))
* implement HTTP ingest server and browser extension for capturing Instagram Reels ([9ee1380](https://github.com/AtaCanYmc/reels-wiki/commit/9ee1380b4f849c440232f794392c1a6da7557773))
* implement local semantic search with hybrid keyword and embedding support; add CLI and MCP commands for searching vault notes ([63278a0](https://github.com/AtaCanYmc/reels-wiki/commit/63278a062af390904ed6e5eef53e3e3c28488087))
* implement migration policy and deprecation warnings for configuration; enhance changelog and documentation ([f035a1a](https://github.com/AtaCanYmc/reels-wiki/commit/f035a1a6ec5457620eac103be72afb4672a6baa2))
* implement Obsidian plugin with sidebar view; add health check, URL enqueueing, reprocessing, and digest generation features ([2afb4e7](https://github.com/AtaCanYmc/reels-wiki/commit/2afb4e71915c2a428658debbf1684cbba27660d5))
* implement offline queue for saving Instagram URLs and enhance popup UI for syncing and exporting ([e8faa46](https://github.com/AtaCanYmc/reels-wiki/commit/e8faa460dc7f89967517b434561618b98b3fbc6e))
* update architecture documentation and add diagram for core pipeline; enhance README with visual representation ([1c83534](https://github.com/AtaCanYmc/reels-wiki/commit/1c835344b991f6c64323281ebc3adddf647f886d))
* update metadata and documentation to support YouTube Shorts and TikTok; add weekly digest feature ([fd2b8de](https://github.com/AtaCanYmc/reels-wiki/commit/fd2b8dea4c4d1412a86c1f7efcbb022fef5888cc))
* update README with demo video and local HTTP ingest details; add brag-output to .gitignore ([aaed360](https://github.com/AtaCanYmc/reels-wiki/commit/aaed360048703c353d20786da89308056422bfed))
* update roadmap for v0.5.0 with multi-platform support, weekly digest, and extension auto-sync plans ([d50f3e0](https://github.com/AtaCanYmc/reels-wiki/commit/d50f3e01bc6d27981b486eb29492868372a84521))
* update roadmap with planned features for multi-vault profiles, long-form chunking, and near-duplicate concept deduplication ([1e5b0ec](https://github.com/AtaCanYmc/reels-wiki/commit/1e5b0ecc2f65f399295cc93ad05560200fca7ff4))
* update roadmap with planned features for v1.1.0, v1.2.0, and v1.3.0; enhance exit criteria and focus areas ([f90e2b6](https://github.com/AtaCanYmc/reels-wiki/commit/f90e2b6ebd06509be51b4023c77031fea3963806))


### Bug Fixes

* **security:** eliminate polynomial regex in share URL parser ([3cbfd5c](https://github.com/AtaCanYmc/reels-wiki/commit/3cbfd5cf7a0d5e8f473f0750588aa22419c4a0da))

## [0.1.3](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.2...v0.1.3) (2026-11-26)


### Features

* add CSS styles for theming and layout, implement JavaScript for color scheme toggle and interactive features ([66ba631](https://github.com/AtaCanYmc/reels-wiki/commit/66ba631e9f589a898ee5877c3920b7fc5f2cb205))
* add favicon and apple-touch-icon links to enhance site branding ([91e84f3](https://github.com/AtaCanYmc/reels-wiki/commit/91e84f3cf9afaea35adba918518e862e9a999ab3))
* add interactive setup wizard for config and environment files in CLI ([9136c2a](https://github.com/AtaCanYmc/reels-wiki/commit/9136c2a96e9f23907d08c4012a399c8bdc3cb461))
* add support for custom note templates and enhance deployment documentation ([1ebd987](https://github.com/AtaCanYmc/reels-wiki/commit/1ebd987f51bc8955d888584e5fbbc93097758779))
* add support for Ollama as a primary LLM provider in CLI and configuration ([8196363](https://github.com/AtaCanYmc/reels-wiki/commit/81963638a710b67804524d395d9b1adbef1303bb))
* enhance documentation for multi-provider synthesis and unattended deployment, update tool references ([007d35c](https://github.com/AtaCanYmc/reels-wiki/commit/007d35c7759444bfcc979797796b03dc3eed527d))
* enhance stats command to include artifact counts, extraction stages, and LLM usage metrics ([c496f4a](https://github.com/AtaCanYmc/reels-wiki/commit/c496f4adc38ab13e09883a6f445889501b5cc300))
* implement Jinja2 prompt rendering for synthesizer and add new templates ([0cf8aa8](https://github.com/AtaCanYmc/reels-wiki/commit/0cf8aa824c324ff007c271058a5d2e9c50fcb4f4))
* refactor module structure and update imports for ingestion and interfaces ([faab430](https://github.com/AtaCanYmc/reels-wiki/commit/faab430f465e069ba9ded0bdf155e1deaf94d292))
* remove logo bg ([b80d2f6](https://github.com/AtaCanYmc/reels-wiki/commit/b80d2f685ccd245e8d242846d22ec7b23f311cf8))
* resolve Instagram share URLs and enhance image extraction for posts without video ([8ec254b](https://github.com/AtaCanYmc/reels-wiki/commit/8ec254bc05139dc1f57d8baf71beb70031cf5dea))
* update Groq model configuration to use openai/gpt-oss-120b and add providers guide ([b37b84a](https://github.com/AtaCanYmc/reels-wiki/commit/b37b84a623839354516b216330c7c377ecbc6e39))
* update roadmap to mark v0.3.0 as completed and enhance content hash reprocessing logic ([3f9e736](https://github.com/AtaCanYmc/reels-wiki/commit/3f9e7360cc92b7d269e730f034695349ba73af54))


### Documentation

* add saved posts workflow guide and sync repository layout ([64abc00](https://github.com/AtaCanYmc/reels-wiki/commit/64abc009f5e3e1834c7ec48e8dccaa56643f6a91))

## [0.1.2](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.1...v0.1.2) (2026-11-23)


### Features

* enhance CLI output with Rich UI for various commands and add JSON mode support ([8ed0f13](https://github.com/AtaCanYmc/reels-wiki/commit/8ed0f133d186a0b3a6ff0f17a54678d44a88a3d3))
* implement v0.2.0 quality gates, doctor CLI, tests, and troubleshooting docs ([0d1f3b6](https://github.com/AtaCanYmc/reels-wiki/commit/0d1f3b65300b8f7b80b2d33c9481fc2755464a02))

## [0.1.1](https://github.com/AtaCanYmc/reels-wiki/compare/v0.1.0...v0.1.1) (2026-11-23)


### Features

* add initial HTML structure and GitHub Pages deployment workflow ([886868c](https://github.com/AtaCanYmc/reels-wiki/commit/886868cc356aacf5dbacb7839e5b15e722fb51b8))
* enhance error handling and redact sensitive information in Telegram bot ([55e4af8](https://github.com/AtaCanYmc/reels-wiki/commit/55e4af86fdf9d69311478ed3608503422188fb50))
* update project metadata and add PyPI publishing workflow ([23887b9](https://github.com/AtaCanYmc/reels-wiki/commit/23887b919460608ca88bb4923539fd938804e221))


### Code Refactoring

* rename enqueue_url to enqueue and get_stats to queue_stats in CLI and Telegram bot tests ([736a64c](https://github.com/AtaCanYmc/reels-wiki/commit/736a64cf17e10efbb7b3f17162c8c1e74be926ba))
* update function names and improve config handling in CLI and server modules ([6616b6d](https://github.com/AtaCanYmc/reels-wiki/commit/6616b6d003fe2696a880a8da671f5b6b139779f0))


### Documentation

* add architecture and configuration documentation for reels-wiki ([ec038e4](https://github.com/AtaCanYmc/reels-wiki/commit/ec038e47813c3e1ce7c031ac7bfa8cf4d73710de))
* add example walkthrough and step-by-step guide to documentation ([f7fd7ca](https://github.com/AtaCanYmc/reels-wiki/commit/f7fd7cac6b3f81702a700d2af19f8d2bcab5d7ab))
* add examples for CLI commands and configuration in documentation ([1e2f44a](https://github.com/AtaCanYmc/reels-wiki/commit/1e2f44af34ec89d7e6e3d1e0abf05312c62db211))
* add logo to README for branding ([85f3081](https://github.com/AtaCanYmc/reels-wiki/commit/85f3081dbb9425f15109c4fd2e3a071155f86431))
* enhance README with detailed setup instructions and usage examples ([62cf4eb](https://github.com/AtaCanYmc/reels-wiki/commit/62cf4ebc05f254636aabf9202f17e7aa0e38d5f0))
