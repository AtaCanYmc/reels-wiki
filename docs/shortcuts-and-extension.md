[Back to Documentation](README.md)

# Apple Shortcuts & Browser Extension

Capture Instagram Reels/posts, YouTube Shorts, and TikTok videos directly into your `reels-wiki` queue without opening Telegram:

- **iOS / macOS Apple Shortcuts**: Share from mobile or desktop apps via the Share Sheet over HTTP.
- **Chrome / Firefox Extension**: One-click popup and right-click context menu capture (`extension/`), with automatic offline queueing when the local server is asleep.

Both interfaces connect to the built-in `reels-sync serve` HTTP ingest endpoint.

---

## 1. Start the Local HTTP Server (`reels-sync serve`)

Run the server locally on loopback (`127.0.0.1:8765`):

```bash
reels-sync serve
```

By default, `reels-sync serve` enforces authentication even on loopback: if `REELS_WIKI_HTTP_TOKEN` is unset, it generates an ephemeral session token and prints it at startup. All requests are also validated against loopback `Host` headers (DNS rebinding protection) and an explicit `Origin` allowlist (`127.0.0.1`, `localhost`, browser extensions, and `app://obsidian.md`) instead of wildcard CORS.

### LAN / Tailscale Access (Required for iPhone Share Sheet)

When binding to a non-loopback address (for example `0.0.0.0` over Tailscale or home LAN), `reels-sync serve` requires an explicit `REELS_WIKI_HTTP_TOKEN` in `.env` or your environment:

```env
REELS_WIKI_HTTP_TOKEN=your_random_secret_token
```

```bash
reels-sync serve --host 0.0.0.0 --port 8765
```

| Endpoint | Method | Body / Headers | Effect |
| :--- | :--- | :--- | :--- |
| `/health` | `GET` | None | Returns `{"ok": true}` |
| `/stats` | `GET` | `Authorization: Bearer <token>` | Returns queue counts and extracted artifact metrics |
| `/queue` | `GET` | Query `?status=pending&limit=20` + Bearer token | Lists recent queue items ordered by `updated_at` (with secret redaction on errors) |
| `/search` | `GET` | Query `?q=<term>&limit=10` + Bearer token | Searches vault Markdown notes and returns matches |
| `/ingest` | `POST` | JSON `{"url": "...", "source": "shortcut", "process": false}` + Bearer token | Deduplicates and enqueues shortcode; optionally processes immediately when `"process": true` |
| `/process` | `POST` | JSON `{"limit": 10, "dry_run": false, "retry_failed": false, "force": false}` + Bearer token | Processes pending (or failed) queue items into Obsidian notes |
| `/reprocess` | `POST` | JSON `{"shortcode": "..."}` or `{"all": true}` + Bearer token | Re-synthesizes stored JSON artifact offline |
| `/digest` | `POST` | JSON `{"days": 7, "tag": null, "dry_run": false}` + Bearer token | Generates weekly or topic-scoped digest note |

### HTTP Endpoint Tests (`bruno/`)

Run the included Bruno API collection against a running `reels-sync serve` instance. It covers the v0 capture routes above (requests 01 to 11) and the read-only [HTTP read API v1](cli-and-mcp.md#http-read-api-v1) over the library (requests 12 to 20):

```bash
REELS_WIKI_HTTP_TOKEN=<token> make serve      # terminal 1
make api-test TOKEN=<token>                    # terminal 2, needs: npm install -g @usebruno/cli
```

`make api-test` runs `cd bruno && bru run -r --env local --env-var baseUrl=http://$(HOST):$(PORT) --env-var token=<token>`. Without a fixed token, use the session token `reels-sync serve` prints at startup. Requests 16 and 17 read the first source and item that request 15 finds; on an empty library they accept a 404. Run `make library-import` first to fill the library from stored artifacts.

Note: requests 03 to 05 enqueue real URLs and 07 reprocesses a shortcode, so point the collection at a test vault or library, not your main one.

---

## 2. iOS / macOS Apple Shortcuts Setup

1. Open the **Shortcuts** app on iPhone or Mac and tap **+**.
2. Open shortcut details (`i`) and enable **Show in Share Sheet** (accept **URLs** and **Text**).
3. Add **Get Contents of URL**:
   - **URL**: `http://<mac-ip-or-tailscale-host>:8765/ingest`
   - **Method**: `POST`
   - **Headers**:
     - `Content-Type`: `application/json`
     - `Authorization`: `Bearer <your_REELS_WIKI_HTTP_TOKEN>`
   - **Request Body** (JSON):
     - `url`: `Shortcut Input`
     - `source`: `shortcut`
4. Optional: add **Show Notification** displaying `Contents of URL` so you see `enqueued` or `duplicate` immediately.

Now tap **Share > More > Save to reels-wiki** from any Instagram Reel on iOS or macOS.

---

## 3. Chrome & Firefox Extension (`extension/`)

Supports **Instagram** (Reels and posts), **YouTube Shorts**, and **TikTok** URLs via either the toolbar popup (`Alt+Shift+S`) or the right-click context menu (**Save to reels-wiki**):

- **Live status bar**: Displays `pending`, `processed`, and `failed` counts from `GET /stats`.
- **Save & immediate processing**: Toggle **Process immediately** to send `"process": true` with `POST /ingest`, or run batches anytime via **Process Queue Now** (`POST /process`).
- **Retry failed**: Appears automatically when `failed > 0` (`POST /process` with `retry_failed: true`).
- **Vault search**: Query saved Obsidian notes directly inside the popup (`GET /search`).

### Chrome / Edge / Brave / Arc

Install from the [Chrome Web Store](https://chromewebstore.google.com/detail/reels-wiki-capture/cenhmdpdngcmjhhllfmgndkcgmfcefhc), or load unpacked from source:

1. Open `chrome://extensions` and enable **Developer mode**.
2. Click **Load unpacked** and select the `extension/` folder in this repository.
3. Open any Instagram, YouTube Shorts, or TikTok tab, click the **reels-wiki Capture** icon (or right-click the page/link), and choose **Save to Queue**.

### Firefox

1. Open `about:debugging#/runtime/this-firefox`.
2. Click **Load Temporary Add-on...** and select `extension/manifest.json`.
3. Click the extension icon on any supported tab to enqueue the URL.

### Safari (macOS + Xcode)

Since `extension/` targets Manifest V3, generate a local Safari Web Extension Xcode project under `dist/safari-extension` via `make`:

```bash
make build-safari-extension
```

Or invoke Apple's converter directly:

```bash
xcrun safari-web-extension-converter extension/ \
  --project-location dist/safari-extension \
  --app-name "reels-wiki Capture" \
  --bundle-identifier com.atacanymc.reels-wiki \
  --macos-only --force --no-open --no-prompt
```

1. Open the generated Xcode project and build/run once (**Run** / `Cmd+R`).
2. In Safari, enable **Settings > Developer > Allow unsigned extensions** (App Store distribution requires an Apple Developer account).
3. Enable **reels-wiki Capture** under **Settings > Extensions** and grant access for `127.0.0.1` / `localhost`.

> Without Xcode, use **Apple Shortcuts** (Section 2) from the Safari Share menu on macOS and iOS.

### Offline Queue & Automatic Background Sync

If `reels-sync serve` is unreachable when you capture a URL, the extension stores it locally in `pendingQueue` (`chrome.storage.local`) instead of failing:

- **Automatic retry**: `background.js` runs a `chrome.alarms` schedule every 5 minutes (plus on browser startup) that probes `GET /health` and flushes queued URLs automatically once `reels-sync serve` comes online.
- **Manual controls**: When queued items exist offline, the popup reveals **Sync** (flush immediately) and **Export JSON** (download pending items).

### Store Packaging & Privacy

- Chrome Web Store submission copy and permissions justification: [`extension/STORE_LISTING.md`](../extension/STORE_LISTING.md)
- Extension privacy policy (zero remote data collection): [`site/privacy.html`](../site/privacy.html)

---

## 4. Native Obsidian Community Plugin (`obsidian-plugin/`)

Control your local `reels-wiki` pipeline directly inside an Obsidian sidebar view backed by `reels-sync serve`:

1. Run `make build-obsidian-plugin` (or copy `manifest.json`, `main.js`, and `styles.css` from `obsidian-plugin/`) into `<YourVault>/.obsidian/plugins/reels-wiki/`.
2. Start `reels-sync serve`.
3. Enable **reels-wiki** in Obsidian under **Settings > Community plugins**, open the sidebar via the film ribbon icon, and trigger queue health checks, URL ingest, active-note reprocessing, or 7-day digests.
