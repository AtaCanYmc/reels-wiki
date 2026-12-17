// reels-wiki Studio. Builds every element with textContent: no data is ever parsed as HTML.
import { initAiPanel, loadAiPanel } from './ai.js';
import { initConfigPanel, loadConfigPanel } from './config.js';

const TOKEN_KEY = 'reels-wiki-studio-token';
const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v; else node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function setStatus(text, isError = false) {
  const s = $('status');
  s.textContent = text;
  s.classList.toggle('err', isError);
  if (!isError && typeof updateConn === 'function') updateConn();
}

async function api(path, payload) {
  const token = sessionStorage.getItem(TOKEN_KEY) || '';
  const headers = token ? { Authorization: 'Bearer ' + token } : {};
  const init = { headers, cache: 'no-store' };
  if (payload !== undefined) {
    init.method = 'POST';
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(payload);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    const err = new Error('The server did not answer ' + path);
    err.status = 0;
    throw err;
  }
  if (res.status === 401) {
    const err = new Error('Unauthorized');
    err.status = 401;
    err.body = {};
    throw err;
  }
  let body;
  try { body = await res.json(); } catch { body = { error: 'HTTP ' + res.status + ' (not JSON)' }; }
  if (!res.ok) {
    const err = new Error(body.error || ('HTTP ' + res.status));
    err.status = res.status;
    err.body = body;
    throw err;
  }
  return body;
}

// The write routes (S4) need http.write_api; every [data-write] control follows it.
let writeApi = false;
function applyWriteApi(on) {
  writeApi = Boolean(on);
  for (const b of document.querySelectorAll('[data-write]')) b.disabled = !writeApi;
  for (const h of document.querySelectorAll('[data-write-off]')) h.hidden = writeApi;
}

const pill = (ok) => el('span', { class: 'pill ' + (ok === null || ok === undefined ? 'na' : ok ? 'ok' : 'bad') },
  ok === null || ok === undefined ? 'n/a' : ok ? 'OK' : 'FAIL');
const fmtBytes = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : n + ' B';
// Flat objects and arrays read as "processed 6 · skipped 1" / "1, 2"; nested ones stay JSON.
const flat = (v) => Object.values(v).every((x) => x === null || typeof x !== 'object');
const show = (v) => {
  if (v === null || v === undefined) return '';
  if (Array.isArray(v)) return flat(v) ? v.join(', ') : JSON.stringify(v);
  if (typeof v === 'object') return flat(v) ? Object.entries(v).map(([k, x]) => `${k.replace(/_/g, ' ')} ${x}`).join(' · ') : JSON.stringify(v);
  return String(v);
};

// A titled key/value card. ``fix`` (shown only when ok is false) says how to resolve the problem; values that are
// already DOM nodes (copyable ids, links) are kept as they are.
function card(title, ok, rows, fix) {
  return el('div', { class: 'card' + (ok === false ? ' card-bad' : '') },
    el('h4', {}, title, ok === 'info' ? null : pill(ok)),
    el('dl', {}, Object.entries(rows).filter(([, v]) => v instanceof Node || show(v) !== '')
      .flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v instanceof Node ? v : show(v))])),
    ok === false && fix ? (typeof fix === 'string' ? el('p', { class: 'fix' }, fix) : fix) : null);
}

function table(headers, rows) {
  return el('table', {},
    el('thead', {}, el('tr', {}, headers.map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.map((r) => el('tr', {}, r.map((c) => c instanceof Node ? el('td', {}, c) : el('td', { class: typeof c === 'number' ? 'num' : '' }, show(c)))))));
}

// ------------------------------------------------------------------ shared UX helpers
// Copyable commands, empty/loading states and errors that say how to fix them.
async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = el('textarea', { class: 'offscreen', 'aria-hidden': 'true' }); ta.value = text; document.body.append(ta);
    ta.select(); document.execCommand('copy'); ta.remove();
  }
  if (btn) { const old = btn.textContent; btn.textContent = 'Copied'; setTimeout(() => { btn.textContent = old; }, 1200); }
}

function copyButton(text, label = 'Copy') {
  const b = el('button', { type: 'button', class: 'copy', title: 'Copy to clipboard' }, label);
  b.addEventListener('click', (ev) => { ev.stopPropagation(); copyText(text, b); });
  return b;
}

// One shell command with a copy button and an optional explanation.
function cmd(text, desc) {
  return el('div', { class: 'cmd' }, el('code', {}, text), copyButton(text), desc ? el('span', { class: 'cmd-desc' }, desc) : null);
}

// A value worth copying (ids, paths): monospace with a small copy button.
function copyable(text) {
  if (text === null || text === undefined || text === '') return '';
  return el('span', { class: 'copyable' }, el('span', { class: 'mono' }, String(text)), copyButton(String(text), '⧉'));
}

const curlFor = (path) => 'curl -s -H "Authorization: Bearer $REELS_WIKI_HTTP_TOKEN" "' + location.origin + path + '"';

function loading(node, text = 'Loading...') {
  node.replaceChildren(el('p', { class: 'muted loading' }, el('span', { class: 'spin' }), ' ' + text));
}

function emptyState(title, body, commands = []) {
  return el('div', { class: 'empty' }, el('strong', {}, title), body ? el('p', {}, body) : null, ...commands.map(([c, d]) => cmd(c, d)));
}

// Turn an API or network error into what happened and what to do about it.
function explainError(err) {
  const b = err.body || {};
  const fixes = [];
  const cmds = [];
  let title = err.message || 'Something went wrong';
  if (err.status === 0) {
    title = 'The Studio server is not reachable.';
    fixes.push('Start it again in a terminal, then reload this page.');
    cmds.push(['reels-sync studio', 'serves the Studio on http://127.0.0.1:8765/studio']);
  } else if (err.status === 401) {
    title = 'The API token is missing or wrong.';
    fixes.push('Paste the token that reels-sync studio (or serve) printed into the field at the top right.');
    fixes.push('Each server start makes a new token unless REELS_WIKI_HTTP_TOKEN is set.');
    cmds.push(['export REELS_WIKI_HTTP_TOKEN="$(openssl rand -hex 24)"', 'a fixed token for every start (set it before starting the server)']);
  } else if (err.status === 403 && /write API disabled/.test(err.message)) {
    title = 'This action changes data, and the Studio write API is off.';
    fixes.push('Set http.write_api: true in config.yaml and restart the server, or try it in a mock sandbox.');
    cmds.push(['reels-sync studio --mock --sandbox ./reels-wiki-studio-sandbox', 'a sandbox with writes on and no paid calls']);
  } else if (err.status === 403) {
    fixes.push('Open the Studio from the address the server printed (127.0.0.1 or localhost); other pages and extensions are refused.');
  } else if (err.status === 503 && b.setup_required) {
    title = 'reels-wiki is not set up yet.';
    fixes.push('Finish the setup wizard (Settings: Setup wizard).');
  } else if (err.status === 409) {
    if (b.reason) fixes.push('Reason: ' + b.reason.replace(/_/g, ' ') + '.');
    fixes.push('Refresh to load the current state, then try again.');
  } else if (err.status === 404) {
    fixes.push('It may have been removed or renamed; refresh the list.');
  } else if (err.status >= 500) {
    fixes.push('Open System Diagnostics and read the newest ERROR lines in Logs; the full traceback is in the terminal running the server.');
  }
  if (b.hint) fixes.unshift(b.hint);
  return { title, fixes, cmds };
}

function errorBox(err) {
  const e = explainError(err);
  return el('div', { class: 'errbox', role: 'alert' }, el('strong', {}, e.title),
    e.fixes.length ? el('ul', {}, e.fixes.map((f) => el('li', {}, f))) : null,
    ...e.cmds.map(([c, d]) => cmd(c, d)),
    err.status ? el('span', { class: 'muted small' }, 'HTTP ' + err.status) : null);
}

function showError(err) {
  const s = $('status');
  s.classList.add('err');
  s.replaceChildren(errorBox(err));
  updateConn(err.status === 0 ? 'down' : err.status === 401 ? 'token' : null);
}

function updateConn(state) {
  const c = $('conn');
  if (!c) return;
  const st = state || (sessionStorage.getItem(TOKEN_KEY) ? 'ok' : 'token');
  c.className = 'conn conn-' + st;
  c.textContent = { ok: 'connected', token: 'token needed', down: 'server unreachable' }[st];
  c.title = location.origin;
}

// In a mock sandbox the terminal commands would act on the real configuration, not on this sandbox.
let studioMock = false;
const mockNote = () => studioMock ? el('p', { class: 'hint small' },
  'This Studio runs a mock sandbox. The commands below use your real configuration, not this sandbox.') : null;

// Per-panel help: what it is for, the concepts it shows, and the matching CLI and API.
const PANEL_HELP = {
  diagnostics: {
    intro: 'Checks that everything reels-wiki needs is installed and healthy: Python, FFmpeg, API keys, the queue and library databases, providers and storage.',
    concepts: [
      ['Doctor', 'the same checks as reels-sync doctor. A red card blocks processing or a step of it; each card says what is missing.'],
      ['Queue database', 'sources/.reels_queue.sqlite: one row per captured URL with its status, attempts and lease.'],
      ['Knowledge Library', 'sources/library.sqlite: sources, timed evidence, processing runs and knowledge items. It works without Obsidian.'],
      ['Reconcile', 'compares the queue, the stored artifacts and the library and lists what is out of step (read-only here).'],
      ['Write API', 'http.write_api. Off by default; when off, the Studio only reads.'],
    ],
    cli: [['reels-sync doctor', 'the same health checks in the terminal'], ['reels-sync --json stats', 'queue counts as JSON'],
      ['reels-sync library doctor', 'reconcile report'], ['reels-sync library doctor --repair', 're-import artifacts missing from the library']],
    api: ['/v1/system/health?deep=1', '/v1/system/providers', '/v1/system/storage', '/v1/system/config', '/v1/system/logs?level=WARNING'],
  },
  queue: {
    intro: 'Every captured URL is a job in the queue. Follow a job through its states, see why it failed, and requeue it.',
    concepts: [
      ['pending', 'waiting to be processed.'], ['processing', 'a worker holds its lease right now.'],
      ['processed', 'done: artifact saved and knowledge written.'], ['skipped', 'nothing worth keeping (for example an empty reel); the reason is shown.'],
      ['failed', 'the last attempt failed. A retryable error is tried again after a delay; see Retry.'],
      ['dead_letter', 'gave up after the maximum attempts or a permanent error. Requeue it once the cause is fixed.'],
      ['Lease, epoch, token', 'with queue.fencing on, a worker claims a job for a limited time (lease) and must keep a heartbeat. The epoch counts claims; the token proves which worker may write. Only fingerprints are shown.'],
    ],
    cli: [['reels-sync process --limit 5', 'process up to five pending jobs'], ['reels-sync process --retry-failed', 'also retry failed jobs'],
      ['reels-sync process --dry-run', 'show what would run, change nothing'], ['reels-sync --json stats', 'counts per status']],
    api: ['/v1/queue/jobs?status=failed', '/v1/queue/jobs/<shortcode>', '/v1/queue/jobs/<shortcode>/events'],
  },
  evidence: {
    intro: 'Inspect what was extracted from each reel and where every knowledge item came from.',
    concepts: [
      ['Source', 'one reel or post, identified by a stable source id.'],
      ['Evidence segment', 'a piece of caption, subtitle, transcript, OCR or visual description, with its time in the video when known.'],
      ['Artifact', 'the stored extraction (sources/reels/<id>.json) that evidence came from.'],
      ['Run', 'one extraction or synthesis pass, with its stages, timing, tokens and cost.'],
      ['Item', 'a knowledge item (fact, how-to, warning...) that cites evidence ids.'],
    ],
    cli: [['reels-sync library import --dry-run', 'what a backfill from stored artifacts would add'], ['reels-sync library import', 'backfill the library (idempotent)']],
    api: ['/v1/library/sources?limit=20', '/v1/library/sources/<source_id>', '/v1/library/sources/<source_id>/runs', '/v1/library/runs/<run_id>', '/v1/library/evidence/<evidence_id>'],
  },
  capture: {
    intro: 'Add reels to the queue by URL, or check what adding one would do without writing anything.',
    concepts: [
      ['Supported URLs', 'Instagram /reel/, /reels/, /p/, /tv/ and share links; YouTube Shorts; TikTok videos.'],
      ['Duplicates', 'a URL already in the queue is reported with its status and never queued twice.'],
      ['Source label', 'where a capture came from (studio, cli, telegram, extension); shown in the queue.'],
    ],
    cli: [['reels-sync ingest "https://www.instagram.com/reel/SHORTCODE/"', 'queue one URL'], ['reels-sync import-ig ~/Downloads/instagram-export', 'queue every saved post from an Instagram data export']],
    api: [],
  },
  processing: {
    intro: 'Run the pipeline from here and watch each item finish. Tasks run in the background, one at a time.',
    concepts: [
      ['Process', 'extracts pending jobs (metadata, subtitles, transcription, frames), then writes knowledge items (and notes, if a notes folder is set).'],
      ['Reprocess', 'writes knowledge again from stored artifacts: nothing is downloaded or transcribed again.'],
      ['Process lock', 'one processor per library. A task started while a CLI run holds the lock ends with that error.'],
      ['Run metrics', 'wall time per stage, tokens and cost from the library runs. Cost needs a pricing: table.'],
    ],
    cli: [['reels-sync process', 'process every pending job'], ['reels-sync reprocess SHORTCODE', 're-synthesize one stored artifact'],
      ['reels-sync reprocess --all --dry-run', 'preview reprocessing everything'], ['reels-sync studio --mock --sandbox ./reels-wiki-studio-sandbox --process', 'try it offline with synthetic reels']],
    api: ['/v1/tasks', '/v1/library/run-metrics'],
  },
  review: {
    intro: 'Accept, reject or edit the knowledge items extracted from your reels. Your decisions are kept when a reel is processed again.',
    concepts: [
      ['Review status', 'unreviewed, accepted, edited or rejected. Rejected items are hidden from search unless asked for.'],
      ['Lifecycle', 'active; needs_review when the extractor was unsure; superseded when a newer run replaced it.'],
      ['Edit', 'stored as an override beside the original, so the original text stays available and Restore brings it back.'],
      ['Revision', 'a fingerprint of the item; a save is refused (stale) if someone changed it since you opened it.'],
    ],
    cli: [['reels-sync library search "query" --include-rejected', 'search including rejected items']],
    api: ['/v1/library/items?review_status=unreviewed', '/v1/library/items/<item_id>', '/v1/library/items/<item_id>/reviews'],
  },
  ai: {
    intro: 'Connect any OpenAI-compatible cloud API or local server with your own key, and pick the model, fallbacks and limits for each task.',
    concepts: [
      ['Provider', 'a connection: base URL, how the key is sent, extra headers and body parameters. Presets (openrouter, qwen, groq, gemini, openai, ollama, lmstudio, vllm...) need no entry.'],
      ['Model reference', 'provider:model_id, split at the first colon, so ollama:llama3.1:8b and openrouter:qwen/qwen3 both work.'],
      ['Task', 'synthesis, extraction, vision, transcription, embeddings, classification, reranking. An unset task keeps the synthesis.* and extraction.* settings.'],
      ['Fallbacks', 'tried in order when a model fails: rejected key, unknown model, outage, a prompt over its context window, or invalid output after retries.'],
      ['Capabilities', 'detected from the provider\'s model list, then the model name, then the preset; set them under ai.providers.<name>.models when detection is wrong.'],
      ['Keys', 'stored in .env beside config.yaml (mode 600), referenced by api_key_env, redacted from logs and never returned by the API.'],
    ],
    cli: [['reels-sync doctor', 'shows whether each routed task has a model with its key'], ['reels-sync --json doctor', 'the same as JSON, including the routes']],
    api: ['/v1/ai/overview', '/v1/ai/config', '/v1/ai/providers/<name>/models'],
  },
  config: {
    intro: 'Edit config.yaml and the .env beside it from one place: a form for every setting, raw editors with live validation, API keys, where each environment value comes from, and a history you can roll back.',
    concepts: [
      ['Approved files', 'only the config.yaml reels-wiki loads and the .env next to it. No other path can be read or written from here.'],
      ['Masked secrets', 'credentials arrive as ********. Leave the mask in place to keep the stored value; type a new one to replace it.'],
      ['Review first', 'every save shows the before/after diff and validation and needs your confirmation. A backup is kept before each write.'],
      ['Precedence', 'environment variables win over .env, and REELS_WIKI_VAULT / REELS_WIKI_LIBRARY win over config.yaml. Conflicts are listed at the top.'],
      ['Reload or restart', 'reels-sync studio can reload itself on the saved files; other servers (serve, telegram, mcp) need a restart.'],
      ['Who can use it', 'http.config_editor: local (default) answers only on this computer and needs the token. Saving also needs http.write_api or reels-sync studio --setup.'],
    ],
    cli: [['reels-sync studio --setup', 'start the Studio with saving enabled for the setup wizard and this page'], ['reels-sync doctor', 'check the saved configuration']],
    api: ['/v1/config/state', '/v1/config/file?file=config', '/v1/config/schema', '/v1/config/environment', '/v1/config/conflicts', '/v1/config/history?file=env'],
  },
  search: {
    intro: 'Search the Knowledge Library and see exactly how the query was read and why each result matched.',
    concepts: [
      ['FTS5 / bm25', 'SQLite full-text search; bm25 ranks by how often and where the words appear. Lower raw scores rank higher.'],
      ['Tokens', 'the words the query was split into, after lower-casing and folding Turkish ı to i.'],
      ['AND, then OR', 'results must contain every token; with no AND match, any token is enough.'],
      ['Retrieval gate', 'a fixed corpus and query set that must not get worse when search changes.'],
    ],
    cli: [['reels-sync library search "redis ttl"', 'the same search in the terminal'], ['make retrieval-gate', 'run the gate from a checkout']],
    api: ['/v1/library/search?q=redis', '/v1/library/search/explain?q=redis', '/v1/library/eval'],
  },
};

function renderHelp(name) {
  const h = PANEL_HELP[name];
  const sec = $('panel-' + name);
  if (!h || !sec || sec.querySelector('.panel-help')) return;
  const box = el('div', { class: 'panel-help' }, el('p', { class: 'intro' }, h.intro));
  const details = el('details', { class: 'help' }, el('summary', {}, 'How this works, CLI and API'));
  if (h.concepts.length) details.append(el('h4', {}, 'Concepts'), el('dl', { class: 'concepts' }, h.concepts.flatMap(([t, d]) => [el('dt', {}, t), el('dd', {}, d)])));
  if (h.cli.length) details.append(el('h4', {}, 'Same thing from the terminal'), ...[mockNote()].filter(Boolean), ...h.cli.map(([c, d]) => cmd(c, d)));
  if (h.api.length) {
    details.append(el('h4', {}, 'API used by this page'),
      el('p', { class: 'muted small' }, 'Every /v1 route needs the token. Export the one you pasted as REELS_WIKI_HTTP_TOKEN to run these; replace <...> with a real id.'),
      ...h.api.map((p) => cmd(curlFor(p))));
  }
  box.append(details);
  sec.querySelector('.panel-head').after(box);
}

function renderHealth(h) {
  $('hints').replaceChildren(...(h.hints || []).map((t) => el('div', { class: 'hint' }, t)));
  const d = h.doctor;
  const keyEnv = d.api_keys.primary_provider === 'gemini' ? 'GEMINI_API_KEY' : 'GROQ_API_KEY';
  const cards = [
    card('Python', d.python.ok, { version: d.python.version }, 'Install Python 3.10 or newer and reinstall reels-wiki.'),
    card('FFmpeg (optional)', d.ffmpeg.ok ? true : null, { path: d.ffmpeg.path || 'not found: audio transcription and frame reading are skipped' }),
    card('Instagram cookies (optional)', d.cookies.ok ? true : null, { browser: d.cookies.cookies_from_browser, file: d.cookies.cookies_file,
      note: d.cookies.ok ? '' : 'none: public reels still work; private or rate-limited ones may fail' }),
    h.settings.mock_enabled ? card('API keys', 'info', { status: 'not needed: mock mode uses the mock provider and makes no network calls' }) : card('API keys', d.api_keys.ok, { primary: d.api_keys.primary_provider, fallback: d.api_keys.fallback_provider,
      groq: d.api_keys.groq_configured ? 'set' : 'not set', gemini: d.api_keys.gemini_configured ? 'set' : 'not set' },
    el('div', { class: 'fix' }, 'Add ' + keyEnv + ' to the .env beside config.yaml (or use the Setup wizard), then restart the server.', cmd('reels-sync studio --setup'))),
    h.settings.has_vault
      ? card('Notes folder', d.vault.ok, { path: copyable(d.vault.path), writable: d.vault.writable }, 'Create the folder or make it writable, or switch to library only in the Setup wizard.')
      : card('Notes folder', 'info', { status: 'not used: knowledge lives in the library only (no Obsidian needed)' }),
    card('Library folder', 'info', { path: copyable(h.settings.library_root) }),
    card('Queue database', h.queue.exists ? h.queue.ok : null, { exists: h.queue.exists, schema: show(h.queue.schema_versions) + ' / ' + h.queue.latest_schema,
      integrity: h.queue.integrity, jobs: h.queue.jobs_by_status, note: h.queue.note || h.queue.error },
    'Back up sources/ and run reels-sync library doctor; a failed integrity check means the file is damaged.'),
    card('Library database', h.library.ok, { enabled: h.library.enabled, exists: h.library.exists,
      schema: show(h.library.schema_versions) + ' / ' + h.library.latest_schema, integrity: h.library.integrity,
      'FK problems': h.library.foreign_key_problems, counts: h.library.counts, note: h.library.note || h.library.error },
    el('div', { class: 'fix' }, 'Check the report, then repair from the stored artifacts:', cmd('reels-sync library doctor --repair'))),
  ];
  if (h.reconcile) {
    cards.push(card('Reconcile', h.reconcile.ok, { open: h.reconcile.open, skipped: h.reconcile.skipped,
      issues: (h.reconcile.issues || []).slice(0, 10).map((i) => i.kind + ':' + (i.shortcode || i.path || '')).join(', ') }));
  }
  $('health').replaceChildren(...cards);
  $('mode').textContent = (h.settings.mock_enabled ? 'MOCK · ' : '') + (h.settings.sandbox ? 'sandbox · ' : '')
    + (h.settings.has_vault ? 'vault + library' : 'library only');
  $('mode').classList.toggle('mock', !!h.settings.mock_enabled);
  applyWriteApi(h.settings.write_api);
}

function renderProviders(p) {
  const rows = p.synthesis.map((s) => [s.name, s.role || '', s.model || '', s.key_set === null ? 'not needed' : s.key_set ? 'set' : 'not set', pill(s.ready)]);
  rows.push(['transcription: ' + p.transcription.provider, p.transcription.enabled ? 'enabled' : 'off', p.transcription.model, '', pill(p.transcription.ready)]);
  rows.push(['vision: ' + p.vision.provider, p.vision.enabled ? 'enabled' : 'off', p.vision.model ? p.vision.model + ' x' + p.vision.frames : '', '', pill(p.vision.ready)]);
  $('providers').replaceChildren(
    table(['Provider', 'Role', 'Model', 'Key', 'Ready'], rows),
    el('p', { class: p.paid_calls_possible ? 'hint' : 'muted' }, p.paid_calls_possible
      ? 'Paid API calls are possible with this configuration.' : 'No paid API calls are possible with this configuration.'));
}

function renderStorage(s) {
  const db = (name, d) => [name, d.path, d.exists ? fmtBytes(d.bytes) : 'missing', d.wal_bytes ? fmtBytes(d.wal_bytes) : '', (d.backups || []).join(', ')];
  const files = (name, d) => [name, d.path, fmtBytes(d.bytes), '', d.files + ' files'];
  $('storage').replaceChildren(table(['Item', 'Path', 'Size', 'WAL', 'Backups or files'], [
    db('Queue', s.queue_db), db('Library', s.library_db), files('Artifacts', s.artifacts),
    files('Artifact backups', s.artifact_backups), ['Queue log', s.queue_log.path, fmtBytes(s.queue_log.bytes), '', ''],
    db('Note search embeddings (optional)', s.vault_embeddings_db),
  ]));
}

const SECRET_HELP = {
  groq_api_key: 'GROQ_API_KEY: Groq synthesis and Groq Whisper transcription',
  gemini_api_key: 'GEMINI_API_KEY: Gemini synthesis and frame reading (vision)',
  telegram_bot_token: 'TELEGRAM_BOT_TOKEN: the Telegram capture bot',
  telegram_allowed_chat_id: 'TELEGRAM_ALLOWED_CHAT_ID: the only chat the bot accepts',
  'synthesis.ollama_api_key': 'only for an Ollama server behind an API key',
  REELS_WIKI_HTTP_TOKEN: 'fixed API token for this server; without it each start makes a new one',
};
function renderConfig(c) {
  $('secrets').replaceChildren(table(['Secret', 'Set', 'Used for'], Object.entries(c.secrets).map(([k, v]) => [k, v.set ? 'set' : 'not set', SECRET_HELP[k] || ''])));
  $('config').textContent = JSON.stringify(c.config, null, 2);
}

let logSince = 0;
async function loadLogs(reset = false) {
  if (reset) { logSince = 0; $('logs').textContent = ''; }
  const data = await api('/v1/system/logs?level=' + encodeURIComponent($('loglevel').value) + '&since=' + logSince);
  for (const r of data.records) {
    $('logs').append(el('span', { class: 'log log-' + r.level.toLowerCase() }, r.time + ' ' + r.level.padEnd(7) + ' ' + r.logger + ': ' + r.message + '\n'));
    logSince = Math.max(logSince, r.seq);
  }
  const n = $('logs').childElementCount;
  $('logmeta').textContent = n + ' lines · logger level ' + data.effective_level + ' · secrets are redacted';
  if (!n) $('logs').append(el('span', { class: 'muted' }, 'No log lines at this level yet. Lower the level or run something.'));
  filterLogs();
}

function filterLogs() {
  const q = $('logfilter').value.trim().toLowerCase();
  for (const line of $('logs').querySelectorAll('.log')) line.hidden = !!q && !line.textContent.toLowerCase().includes(q);
}

const visibleLogText = () => [...$('logs').querySelectorAll('.log')].filter((l) => !l.hidden).map((l) => l.textContent).join('');

async function loadDiagnostics() {
  setStatus('Loading...');
  if (!$('health').childElementCount) loading($('health'), 'Running checks...');
  try {
    const deep = $('deep').checked ? '?deep=1' : '';
    const [health, providers, storage, config] = await Promise.all([
      api('/v1/system/health' + deep), api('/v1/system/providers'), api('/v1/system/storage'), api('/v1/system/config'),
    ]);
    renderHealth(health); renderProviders(providers); renderStorage(storage); renderConfig(config);
    await loadLogs(true);
    setStatus('Updated ' + new Date().toLocaleTimeString());
  } catch (err) {
    showError(err);
  }
}

// ------------------------------------------------------------------ Queue Inspector (S1)
const QUEUE_STATUSES = ['pending', 'processing', 'processed', 'skipped', 'failed', 'dead_letter'];
const PAGE = 50;
const queueState = { status: '', offset: 0, selected: null, timer: null };
const dur = (s) => s === null || s === undefined ? '' : (s < 0 ? '-' : '') + (Math.abs(s) >= 60 ? Math.floor(Math.abs(s) / 60) + 'm ' : '') + (Math.abs(s) % 60) + 's';
const safeLink = (url, text) => /^https:\/\//.test(url || '') ? el('a', { href: url, target: '_blank', rel: 'noreferrer noopener' }, text) : text;

function renderTabs(counts, total) {
  const all = Object.values(counts).reduce((a, b) => a + b, 0);
  const tab = (value, label, n) => {
    const b = el('button', { role: 'tab', class: queueState.status === value ? 'active' : '' }, label + ' (' + n + ')');
    b.addEventListener('click', () => { queueState.status = value; queueState.offset = 0; loadQueue(); });
    return b;
  };
  $('q-tabs').replaceChildren(tab('', 'all', all), ...QUEUE_STATUSES.map((s) => tab(s, s.replace('_', ' '), counts[s] || 0)));
  const end = Math.min(queueState.offset + PAGE, total);
  $('q-page').textContent = total ? (queueState.offset + 1) + '-' + end + ' of ' + total : 'no jobs';
  $('q-prev').disabled = queueState.offset === 0;
  $('q-next').disabled = end >= total;
}

function leaseCell(j) {
  if (j.status !== 'processing') return '';
  if (!j.lease_token_fp) return 'unfenced';
  return (j.lease_live ? 'live, ' : 'EXPIRED, ') + dur(j.lease_seconds_left) + ' left';
}

function renderJobs(data) {
  const rows = data.jobs.map((j) => {
    const tr = el('tr', { class: 'clickable' + (queueState.selected === j.shortcode ? ' selected' : '') },
      el('td', { class: 'mono' }, safeLink(j.url, j.shortcode)),
      el('td', {}, el('span', { class: 'st st-' + j.status }, j.status)),
      el('td', { class: 'num' }, j.attempts + '/' + j.max_attempts),
      el('td', { class: 'num' }, String(j.lease_epoch)),
      el('td', { class: 'mono' }, j.lease_token_fp || ''),
      el('td', {}, leaseCell(j)),
      el('td', {}, j.heartbeat_age_seconds === null ? '' : dur(j.heartbeat_age_seconds) + ' ago'),
      el('td', {}, j.retry_in_seconds === null ? '' : 'in ' + dur(j.retry_in_seconds)),
      el('td', {}, j.last_error_class || ''),
      el('td', { class: 'err' }, j.error || j.skip_reason || ''),
      el('td', { class: 'mono' }, j.updated_at));
    tr.addEventListener('click', () => { queueState.selected = j.shortcode; loadJob(j.shortcode); loadQueue(); });
    return tr;
  });
  $('q-table').replaceChildren(el('table', {},
    el('thead', {}, el('tr', {}, ['Job', 'Status', 'Attempts', 'Epoch', 'Token', 'Lease', 'Heartbeat', 'Retry', 'Error class', 'Error or skip reason', 'Updated'].map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.length ? rows : [el('tr', {}, el('td', { colspan: '11' }, queueState.status
      ? emptyState('No ' + queueState.status.replace('_', ' ') + ' jobs.', 'Pick another status above.')
      : emptyState('The queue is empty.', 'Capture a reel in the Capture Playground, or from the terminal:',
        [['reels-sync ingest "https://www.instagram.com/reel/SHORTCODE/"', 'queue one URL']])))])));
}

async function loadQueue() {
  if (!$('q-table').childElementCount) loading($('q-table'), 'Loading jobs...');
  try {
    const q = new URLSearchParams({ limit: String(PAGE), offset: String(queueState.offset) });
    if (queueState.status) q.set('status', queueState.status);
    const data = await api('/v1/queue/jobs?' + q);
    $('q-meta').textContent = data.fencing
      ? 'Fencing on: lease ' + data.lease_ttl_seconds + ' s, heartbeat every ' + data.heartbeat_seconds + ' s. Tokens are shown as fingerprints only.'
      : 'Fencing off (queue.fencing: false): jobs carry no lease token or heartbeat.';
    renderTabs(data.counts, data.total);
    renderJobs(data);
    setStatus('Queue updated ' + new Date().toLocaleTimeString());
  } catch (err) {
    showError(err);
  }
}

async function loadJob(shortcode) {
  try {
    const enc = encodeURIComponent(shortcode);
    const [{ job }, ev] = await Promise.all([api('/v1/queue/jobs/' + enc), api('/v1/queue/jobs/' + enc + '/events')]);
    $('q-detail').hidden = false;
    $('q-detail-title').textContent = 'Job ' + job.shortcode;
    const errHelp = { retryable: 'a temporary problem (network, rate limit, timeout); it is retried automatically after a delay.',
      permanent: 'retrying will not help (bad URL, removed or private reel, invalid key) until the cause is fixed; then requeue.' };
    $('q-detail-card').replaceChildren(
      card('State', !['failed', 'dead_letter'].includes(job.status), { shortcode: copyable(job.shortcode), url: safeLink(job.url, job.url),
        status: job.status, source: job.source, attempts: job.attempts + '/' + job.max_attempts,
        enqueued: job.enqueued_at, updated: job.updated_at, note: job.note_path }),
      card('Lease', job.status === 'processing' ? job.lease_live : null, { owner: job.lease_owner, epoch: job.lease_epoch, token: job.lease_token_fp,
        expires: job.lease_expires_at, heartbeat: job.heartbeat_at }),
      card('Retry', job.last_error_class === 'permanent' ? false : null, { 'error class': job.last_error_class, 'next attempt': job.next_attempt_at, error: job.error },
        errHelp[job.last_error_class]),
      jobDebug(job));
    const requeueable = ['failed', 'dead_letter'].includes(job.status);
    $('q-requeue').hidden = !requeueable;
    $('q-requeue').dataset.shortcode = job.shortcode;
    $('q-requeue').dataset.epoch = String(job.lease_epoch ?? 0);
    $('q-requeue-note').textContent = requeueable
      ? 'Back to pending at lease epoch ' + (job.lease_epoch ?? 0) + '; attempts stay at ' + job.attempts + ' unless reset.' : '';
    renderSandbox(job);
    $('q-events').replaceChildren(ev.events.length ? table(['#', 'Time', 'Event', 'Status', 'Detail'],
      ev.events.map((e) => [e.id, e.created_at, e.event_type, e.status, e.detail || '']))
      : emptyState('No events recorded for this job yet.', 'Events appear when the job is claimed, retried, finished or requeued.'));
  } catch (err) {
    showError(err);
  }
}

// Commands and API calls to reproduce or dig into one job from a terminal.
function jobDebug(job) {
  const sc = job.shortcode;
  const enc = encodeURIComponent(sc);
  const lines = [];
  if (['pending'].includes(job.status)) lines.push(['reels-sync process --limit 1', 'process the next pending job (oldest first)']);
  if (['failed', 'dead_letter'].includes(job.status)) lines.push(['reels-sync process --retry-failed --limit 1', 'retry failed jobs after fixing the cause']);
  if (['processed', 'skipped'].includes(job.status)) lines.push(['reels-sync reprocess ' + sc, 'write knowledge again from the stored artifact (no download)']);
  lines.push(['reels-sync -v process --dry-run', 'see what would run, with debug logging']);
  return el('details', { class: 'help card-wide' }, el('summary', {}, 'Debug this job: CLI and API'), mockNote(),
    ...lines.map(([c, d]) => cmd(c, d)), cmd(curlFor('/v1/queue/jobs/' + enc)), cmd(curlFor('/v1/queue/jobs/' + enc + '/events')),
    el('p', { class: 'muted small' }, 'The stored artifact, when there is one, is sources/reels/' + sc + '.json under the library folder.'));
}

async function requeueJob(ev) {
  ev.preventDefault();
  const form = $('q-requeue');
  const sc = form.dataset.shortcode;
  let message = 'Requeued ' + sc + '.';
  let failed = false;
  try {
    await api('/v1/queue/jobs/' + encodeURIComponent(sc) + '/requeue',
      { expected_epoch: Number(form.dataset.epoch), reset_attempts: $('q-reset').checked });
    $('q-reset').checked = false;
  } catch (err) {
    const reason = err.body && err.body.reason ? ' (' + err.body.reason + ')' : '';
    message = 'Requeue refused: ' + err.message + reason;
    failed = true;
  }
  await Promise.all([loadJob(sc), loadQueue()]);
  setStatus(message, failed);
}

function setAutoRefresh(on) {
  clearInterval(queueState.timer);
  queueState.timer = on ? setInterval(() => { if (!$('panel-queue').hidden) { loadQueue(); if (queueState.selected) loadJob(queueState.selected); } }, 5000) : null;
}

// ------------------------------------------------------------------ Capture Playground (S4)
const captureHistory = [];
function renderCapture(res) {
  const verdict = res.dry_run ? { enqueued: 'Would be queued', duplicate: 'Already known', invalid: 'Not a supported URL' }[res.result]
    : { enqueued: 'Queued', duplicate: 'Already known, not re-queued', invalid: 'Not a supported URL' }[res.result];
  return el('div', { class: 'result ' + res.result },
    el('strong', {}, verdict || res.result), res.dry_run ? el('span', { class: 'muted' }, ' (dry run, nothing written)') : null,
    el('div', { class: 'mono' }, [res.shortcode, res.platform, res.kind, res.url].filter(Boolean).join(' · ')),
    res.status ? el('div', {}, 'Queue status: ', el('span', { class: 'st st-' + res.status }, res.status)) : null,
    res.note_path ? el('div', { class: 'muted' }, 'Note: ' + res.note_path) : null);
}

async function doCapture(dryRun) {
  const url = $('c-url').value.trim();
  if (!url) { setStatus('Paste a URL first.', true); return; }
  try {
    const res = await api('/v1/captures', { url, dry_run: dryRun });
    $('c-result').replaceChildren(renderCapture(res));
    if (!dryRun) {
      captureHistory.unshift([new Date().toLocaleTimeString(), res.result, res.shortcode || '', res.url || url]);
      $('c-history').replaceChildren(table(['Time', 'Result', 'Shortcode', 'URL'], captureHistory.slice(0, 50)));
    }
    setStatus(dryRun ? 'Checked.' : 'Done.');
  } catch (err) {
    if (err.body && err.body.result === 'invalid') { $('c-result').replaceChildren(renderCapture(err.body)); setStatus('Not a supported URL.', true); return; }
    showError(err);
  }
}

async function loadCapture() {
  try { applyWriteApi((await api('/v1/tasks')).write_api); setStatus(''); } catch (err) { showError(err); }
}

// ------------------------------------------------------------------ Processing Lab (S4)
const taskState = { selected: null, timer: null };
function taskSummary(t) {
  const r = t.result || {};
  return ['processed', 'skipped', 'failed'].filter((k) => r[k] !== undefined).map((k) => k + ' ' + r[k]).join(', ');
}

async function loadTasks() {
  try {
    const data = await api('/v1/tasks');
    applyWriteApi(data.write_api);
    if (!data.tasks.length) { $('p-tasks').replaceChildren(emptyState('No tasks yet.', data.write_api ? 'Start processing above; progress shows here as each item finishes.' : 'Starting tasks needs the write API (http.write_api: true). You can also process from the terminal:', data.write_api ? [] : [['reels-sync process', 'process every pending job']])); }
    else {
      const tbl = table(['Task', 'Kind', 'Status', 'Started', 'Events', 'Params'],
        data.tasks.map((t) => [el('span', { class: 'mono' }, t.task_id), t.kind, el('span', { class: 'st st-' + (t.status === 'succeeded' ? 'processed' : t.status === 'failed' ? 'failed' : 'processing') }, t.status),
          t.created_at, t.event_count, JSON.stringify(t.params)]));
      tbl.querySelectorAll('tbody tr').forEach((tr, i) => {
        const id = data.tasks[i].task_id;
        tr.className = 'clickable' + (id === taskState.selected ? ' selected' : '');
        tr.addEventListener('click', () => selectTask(id));
      });
      $('p-tasks').replaceChildren(tbl);
    }
    if (taskState.selected) await loadTask(taskState.selected);
    schedulePoll(Boolean(data.running));
    if (!data.running) loadRunMetrics();
  } catch (err) {
    showError(err);
  }
}

// Run metrics and cost (S8). Cost is micro-dollars from the pricing table; it is $0 when no price is configured.
const usd = (micros) => !micros ? '$0' : '$' + (micros / 1e6).toFixed(micros < 10000 ? 6 : 4);
const msTxt = (v) => v === null || v === undefined ? '' : v >= 1000 ? (v / 1000).toFixed(2) + ' s' : v + ' ms';

async function loadRunMetrics() {
  try {
    const m = await api('/v1/library/run-metrics');
    if (!m.groups.length) { $('p-metrics').replaceChildren(el('p', { class: 'muted' }, 'No runs in the library yet.')); return; }
    $('p-metrics').replaceChildren(
      table(['Kind', 'Engine', '', 'Runs', 'Failed', 'Timed', 'Avg', 'p50', 'Max', 'Avg per stage', 'Tokens in', 'Tokens out', 'Cost', 'Avg cost'],
        m.groups.map((g) => [g.kind, g.engine, el('span', { class: 'pill ' + (g.mock ? 'na' : 'ok') }, g.mock ? 'mock' : 'real'), g.runs, g.failed,
          g.timed_runs, msTxt(g.avg_duration_ms), msTxt(g.p50_duration_ms), msTxt(g.max_duration_ms),
          Object.entries(g.avg_stage_ms).map(([k, v]) => k + ' ' + msTxt(v)).join(', '), g.tokens_in, g.tokens_out,
          usd(g.cost_micros), usd(g.avg_cost_micros)])),
      el('p', { class: 'muted' }, 'Latest ' + m.runs_scanned + ' runs. Runs without a recorded duration (backfilled or older runs) count toward Runs only.'));
  } catch (err) {
    $('p-metrics').replaceChildren(el('p', { class: 'muted' }, err.message));
  }
}

function stageRows(stages) {
  return (stages || []).map((st) => {
    if (typeof st !== 'object' || st === null) return [String(st), '', '', ''];
    const { stage, ms: t, used, ...rest } = st;
    return [stage || '', msTxt(t), used === false ? 'no output' : '', Object.keys(rest).length ? JSON.stringify(rest) : ''];
  });
}

function schedulePoll(running) {
  clearTimeout(taskState.timer);
  taskState.timer = running && !$('panel-processing').hidden ? setTimeout(loadTasks, 1500) : null;
}

async function loadTask(id) {
  const { task } = await api('/v1/tasks/' + encodeURIComponent(id));
  $('p-task').hidden = false;
  $('p-task-title').textContent = 'Task ' + task.task_id;
  const r = task.result || {};
  $('p-task-card').replaceChildren(
    card('Task', task.status === 'running' ? null : task.status === 'succeeded', { kind: task.kind, status: task.status, created: task.created_at,
      finished: task.finished_at, params: task.params, error: task.error }),
    card('Result', task.result ? !(r.failed > 0) : null, { selected: r.selected, processed: r.processed, skipped: r.skipped, failed: r.failed,
      'recovered stale': r.recovered_stale, summary: taskSummary(task) }));
  const modelTxt = (m) => !m ? '' : [m.provider && m.model ? m.provider + ':' + m.model : m.provider || '', m.latency_ms ? m.latency_ms + ' ms' : '',
    m.total_tokens ? m.prompt_tokens + '/' + m.completion_tokens + ' tok' : '', m.errors && m.errors.length ? m.errors.length + ' failed first' : ''].filter(Boolean).join(' · ');
  $('p-events').replaceChildren(task.events.length ? table(['Time', 'Shortcode', 'Result', 'Model', 'Detail'],
    task.events.map((e) => [e.at, e.shortcode || '', e.status || e.result || '', modelTxt(e.synthesis_metrics),
      e.error || e.reason || e.skip_reason || e.note_path || ((e.synthesis_metrics || {}).errors || []).join(' | ')]))
    : el('p', { class: 'muted' }, task.status === 'running' ? 'Waiting for the first item...' : 'No items.'));
  if (task.events_dropped) $('p-events').append(el('p', { class: 'muted' }, task.events_dropped + ' more events were not kept.'));
}

function selectTask(id) { taskState.selected = id; loadTasks(); }

async function startTask(payload) {
  try {
    const { task } = await api('/v1/tasks', payload);
    taskState.selected = task.task_id;
    setStatus('Started ' + task.task_id + '.');
  } catch (err) {
    setStatus(err.status === 409 ? 'A task is already running (' + (err.body.running || '') + '); wait for it to finish.' : err.message, true);
  }
  loadTasks();
}

// ------------------------------------------------------------------ Knowledge Review (S5)
const REVIEW_STATUSES = ['unreviewed', 'accepted', 'edited', 'rejected'];
const ITEM_KINDS = ['product', 'brand', 'idea', 'technique', 'concept', 'business_idea', 'design_reference', 'fact', 'how_to'];
const FIELDS = ['title', 'statement', 'details', 'kind', 'tags'];
const reviewState = { status: 'unreviewed', offset: 0, selected: null, item: null };
const fieldText = (v) => Array.isArray(v) ? v.join(', ') : show(v);

function renderReviewTabs(counts, life, total) {
  const all = Object.values(counts).reduce((a, b) => a + b, 0);
  const tab = (value, label, n) => {
    const b = el('button', { role: 'tab', class: reviewState.status === value ? 'active' : '' }, label + ' (' + n + ')');
    b.addEventListener('click', () => { reviewState.status = value; reviewState.offset = 0; loadReview(); });
    return b;
  };
  $('r-tabs').replaceChildren(tab('', 'all', all), ...REVIEW_STATUSES.map((s) => tab(s, s, counts[s] || 0)));
  $('r-meta').textContent = 'Lifecycle: ' + Object.entries(life).map(([k, v]) => k.replace('_', ' ') + ' ' + v).join(', ')
    + (all ? '' : '. No items yet: knowledge items exist only with synthesis.contract: knowledge.');
  const end = Math.min(reviewState.offset + PAGE, total);
  $('r-page').textContent = total ? (reviewState.offset + 1) + '-' + end + ' of ' + total : 'no items';
  $('r-prev').disabled = reviewState.offset === 0;
  $('r-next').disabled = end >= total;
}

async function loadReview() {
  if (!$('r-table').childElementCount) loading($('r-table'), 'Loading items...');
  try {
    const qs = new URLSearchParams({ limit: String(PAGE), offset: String(reviewState.offset) });
    if (reviewState.status) qs.set('review_status', reviewState.status);
    if ($('r-lifecycle').value) qs.set('lifecycle', $('r-lifecycle').value);
    const [data, tasks] = await Promise.all([api('/v1/library/items?' + qs), api('/v1/tasks')]);
    applyWriteApi(tasks.write_api);
    renderReviewTabs(data.by_review_status, data.by_lifecycle, data.total);
    const tbody = el('tbody', {});
    for (const it of data.items) {
      const tr = el('tr', { class: 'clickable' + (it.item_id === reviewState.selected ? ' selected' : '') },
        el('td', {}, it.title, it.edited ? el('span', { class: 'muted' }, ' (edited)') : null), el('td', {}, it.kind),
        el('td', {}, el('span', { class: 'st st-' + ({ accepted: 'processed', rejected: 'failed', edited: 'processing' }[it.review_status] || 'pending') }, it.review_status)),
        el('td', {}, it.lifecycle.replace('_', ' ')), el('td', {}, clip(it.source_title || it.source_id, 50)),
        el('td', { class: 'num' }, String(it.citation_count)), el('td', { class: 'mono' }, it.updated_at));
      tr.addEventListener('click', () => { reviewState.selected = it.item_id; loadItem(it.item_id); loadReview(); });
      tbody.append(tr);
    }
    $('r-table').replaceChildren(data.items.length ? el('table', {}, el('thead', {}, el('tr', {},
      ['Title', 'Kind', 'Review', 'Lifecycle', 'Source', 'Citations', 'Updated'].map((h) => el('th', {}, h)))), tbody)
      : data.total ? emptyState('No items match these filters.', 'Choose another review status or lifecycle.')
        : emptyState('No knowledge items yet.', 'Items are extracted when reels are processed with the knowledge contract (always on without a notes folder).',
          [['reels-sync process', 'process pending reels']]));
    setStatus('Items updated ' + new Date().toLocaleTimeString());
  } catch (err) { showError(err); }
}

function renderCompare(item) {
  const rows = [el('div', { class: 'h' }, 'Field'), el('div', { class: 'h' }, 'Original (from the model)'), el('div', { class: 'h' }, 'Current')];
  for (const f of FIELDS) {
    const changed = item.edited_fields.includes(f);
    rows.push(el('div', { class: 'h' }, f), el('div', {}, fieldText(item.original[f])),
      el('div', { class: changed ? 'changed' : '' }, fieldText(item[f]), changed ? el('span', { class: 'muted' }, ' (edited)') : null));
  }
  return el('div', { class: 'compare' }, rows);
}

function describeReview(r) {
  const b = r.before || {}; const a = r.after || {};
  const parts = [];
  if (b.review_status !== a.review_status) parts.push('review ' + b.review_status + ' → ' + a.review_status);
  if (b.lifecycle !== a.lifecycle) parts.push('lifecycle ' + b.lifecycle + ' → ' + a.lifecycle);
  const bo = b.overrides || {}; const ao = a.overrides || {};
  for (const f of FIELDS) {
    if (JSON.stringify(bo[f]) !== JSON.stringify(ao[f])) {
      parts.push(f + ': ' + (bo[f] === undefined ? '(original)' : clip(fieldText(bo[f]), 60)) + ' → ' + (ao[f] === undefined ? '(original)' : clip(fieldText(ao[f]), 60)));
    }
  }
  return parts.join('; ') || 'no change';
}

async function loadItem(itemId) {
  try {
    const enc = encodeURIComponent(itemId);
    const [{ item }, hist] = await Promise.all([api('/v1/library/items/' + enc), api('/v1/library/items/' + enc + '/reviews')]);
    reviewState.item = item;
    $('r-detail').hidden = false;
    $('r-title').textContent = item.title;
    $('r-sub').textContent = [item.item_id, item.kind, item.assertion, item.confidence === null ? null : 'confidence ' + item.confidence,
      'review ' + item.review_status, item.lifecycle.replace('_', ' '), item.superseded_by ? 'overlaps ' + item.superseded_by : null,
      'revision ' + item.revision].filter(Boolean).join(' · ');
    $('r-compare').replaceChildren(renderCompare(item));
    $('r-e-title').value = item.title; $('r-e-statement').value = item.statement; $('r-e-details').value = item.details || '';
    $('r-e-kind').replaceChildren(...ITEM_KINDS.map((k) => { const o = el('option', { value: k }, k); if (k === item.kind) o.selected = true; return o; }));
    $('r-e-tags').value = (item.tags || []).join(', ');
    const cites = item.citations.map((c) => {
      const btn = el('button', {}, 'Trace');
      btn.addEventListener('click', () => traceEvidence(item.source_id, c.evidence_id));
      return [btn, c.modality, ms(c.start_ms) + (c.end_ms !== null && c.end_ms !== undefined ? '–' + ms(c.end_ms) : ''),
        el('span', { class: 'excerpt' }, clip(c.excerpt, 200)), c.deep_link ? safeLink(c.deep_link, 'open') : ''];
    });
    $('r-citations').replaceChildren(cites.length ? table(['', 'Modality', 'Time', 'Excerpt', 'Link'], cites) : el('p', { class: 'muted' }, 'No citations.'));
    $('r-history').replaceChildren(hist.reviews.length ? table(['Time', 'Action', 'By', 'Change'],
      hist.reviews.map((r) => [r.created_at, r.action, r.actor, describeReview(r)])) : el('p', { class: 'muted' }, 'Never reviewed.'));
  } catch (err) { showError(err); }
}

async function traceEvidence(sourceId, evidenceId) {
  showPanel('evidence');
  await loadSource(sourceId);
  selectSegment(evidenceId);
}

async function reviewAction(action, edits) {
  const item = reviewState.item;
  if (!item) return;
  const payload = { action, expected_revision: item.revision };
  if (edits) payload.edits = edits;
  let message = 'Item ' + (action === 'restore' ? 'restored' : action + (action.endsWith('e') ? 'd' : 'ed')) + '.';
  let failed = false;
  try {
    await api('/v1/library/items/' + encodeURIComponent(item.item_id) + '/review', payload);
    if (action === 'edit') $('r-edit-box').open = false;
  } catch (err) {
    failed = true;
    message = err.status === 409 ? 'The item changed since you opened it (another tab or a reprocess). It has been reloaded; review it again.'
      : 'Review refused: ' + err.message;
  }
  await Promise.all([loadItem(item.item_id), loadReview()]);
  setStatus(message, failed);
}

function submitEdit(ev) {
  ev.preventDefault();
  const item = reviewState.item;
  if (!item) return;
  const form = { title: $('r-e-title').value.trim(), statement: $('r-e-statement').value.trim(), details: $('r-e-details').value.trim() || null,
    kind: $('r-e-kind').value, tags: $('r-e-tags').value.split(',').map((t) => t.trim()).filter(Boolean) };
  const edits = {};
  for (const f of FIELDS) {
    const cur = f === 'details' ? (item.details || null) : item[f];
    if (JSON.stringify(form[f]) !== JSON.stringify(cur)) edits[f] = form[f];
  }
  if (!Object.keys(edits).length) { setStatus('Nothing changed.'); return; }
  reviewAction('edit', edits);
}

// ------------------------------------------------------------------ Search Workbench (S6)
async function runSearch(ev) {
  if (ev) ev.preventDefault();
  const q = $('s-q').value.trim();
  if (!q) return;
  loading($('s-results'), 'Searching...');
  try {
    const qs = new URLSearchParams({ q, limit: '20' });
    if ($('s-rejected').checked) qs.set('include_rejected', '1');
    const [res, ex] = await Promise.all([api('/v1/library/search?' + qs), api('/v1/library/search/explain?' + new URLSearchParams({ q }))]);
    $('s-meta').textContent = res.count + ' hits · mode ' + res.mode + ' · ' + res.elapsed_ms + ' ms';
    $('s-results').replaceChildren(res.hits.length ? table(['#', 'Kind', 'Title', 'Why it matched', 'Lexical score', 'Vector', 'Review'],
      res.hits.map((h, i) => {
        const why = h.evidence.length ? h.evidence.slice(0, 2).map((e) => e.modality + (e.start_ms === null ? '' : ' ' + ms(e.start_ms)) + ': ' + clip(e.excerpt, 80)).join(' | ')
          : clip(h.text, 120);
        return [i + 1, h.kind, h.title, why, Number(h.score.toFixed(3)), el('span', { class: 'muted' }, 'unavailable'), h.review_status || ''];
      })) : emptyState('No results for "' + q + '".', 'Every word must match first, then any word. Check the tokens on the right, try fewer or other words, or include rejected items.'));
    $('s-explain').replaceChildren(
      card('Query', 'info', { normalized: ex.normalized, tokens: ex.tokens.join(' · '), 'AND match': ex.match_and, 'OR fallback': ex.match_or || 'none (one token)' }),
      card('Per token', 'info', Object.fromEntries(ex.per_token.map((t) => [t.token, t.items + ' items, ' + t.evidence + ' evidence']))),
      card('Policy', 'info', { weights: Object.entries(ex.item_weights).map(([k, v]) => k + ' ' + v).join(', '), tokenizer: ex.tokenizer,
        'normalization v': ex.normalization_version, 'fts policy v': ex.fts_policy_version, 'AND matches': ex.and_matches.items + ' items, ' + ex.and_matches.evidence + ' evidence',
        vector: ex.vector.reason }));
    setStatus('');
  } catch (err) { showError(err); }
}

async function runProbe(ev) {
  ev.preventDefault();
  try {
    const [a, b] = await Promise.all([$('s-probe-a').value, $('s-probe-b').value]
      .map((q) => api('/v1/library/search/explain?' + new URLSearchParams({ q }))));
    const same = JSON.stringify(a.tokens) === JSON.stringify(b.tokens);
    $('s-probe-out').replaceChildren(pill(same), ' ', a.normalized + '  vs  ' + b.normalized + (same ? ' (same tokens)' : ' (different tokens)'));
  } catch (err) { showError(err); }
}

async function runGate() {
  $('s-gate').disabled = true;
  setStatus('Running the retrieval gate...');
  try {
    const g = await api('/v1/library/eval');
    const lex = g.report.methods.lexical;
    const base = (g.baseline.methods.lexical || {});
    const scopes = [['overall', lex.overall, base.overall], ...Object.keys(lex.by_lang).map((k) => ['lang ' + k, lex.by_lang[k], (base.by_lang || {})[k]])];
    const keys = ['ndcg@10', 'recall@20', 'mrr@10', 'unanswerable_empty'];
    const fmt = (cur, ref) => ref === undefined ? cur.toFixed(4) : cur.toFixed(4) + ' (' + (cur - ref >= 0 ? '+' : '') + (cur - ref).toFixed(4) + ')';
    $('s-gate-out').replaceChildren(
      el('p', {}, pill(g.passed), ' ', g.passed ? 'No regression against ' + g.baseline.file : g.regressions.length + ' regression(s)',
        el('span', { class: 'muted' }, ' · corpus ' + g.report.corpus_fingerprint.slice(0, 12) + ' · ' + g.report.documents + ' documents, '
          + g.report.queries + ' queries · p50 ' + lex.latency_ms.p50 + ' ms, p95 ' + lex.latency_ms.p95 + ' ms · vector: unavailable')),
      table(['Scope', 'Queries', ...keys.map((k) => k + ' (Δ baseline)')],
        scopes.map(([name, cur, ref]) => [name, cur.queries, ...keys.map((k) => fmt(cur[k], ref ? ref[k] : undefined))])),
      ...g.regressions.map((r) => el('div', { class: 'hint' }, r)));
    setStatus('Gate finished.');
  } catch (err) { showError(err); }
  $('s-gate').disabled = false;
}

async function loadSearchPanel() { if ($('s-q').value.trim()) await runSearch(); }

// ------------------------------------------------------------------ Evidence Inspector (S2)
const MODALITIES = ['metadata', 'caption', 'subtitle', 'transcript', 'ocr', 'visual'];
const evState = { source: null, segment: null, evidence: [] };
const ms = (v) => v === null || v === undefined ? '' : (Math.floor(v / 60000) + ':' + String(Math.floor(v / 1000) % 60).padStart(2, '0') + '.' + String(v % 1000).padStart(3, '0'));
const clip = (t, n = 140) => (t || '').length > n ? t.slice(0, n - 1) + '…' : (t || '');

async function loadSources() {
  if (!$('e-sources').childElementCount) loading($('e-sources'), 'Loading sources...');
  try {
    const data = await api('/v1/library/sources?limit=100');
    const rows = data.sources.map((s) => {
      const tr = el('tr', { class: 'clickable' + (evState.source === s.source_id ? ' selected' : '') },
        el('td', { class: 'mono' }, s.source_id), el('td', {}, s.title || ''), el('td', {}, s.creator || ''),
        el('td', { class: 'num' }, s.duration_ms ? ms(s.duration_ms) : ''), el('td', { class: 'num' }, String(s.item_count)), el('td', { class: 'mono' }, s.updated_at));
      tr.addEventListener('click', () => loadSource(s.source_id));
      return tr;
    });
    $('e-sources').replaceChildren(el('table', {},
      el('thead', {}, el('tr', {}, ['Source', 'Title', 'Creator', 'Duration', 'Items', 'Updated'].map((h) => el('th', {}, h)))),
      el('tbody', {}, rows.length ? rows : [el('tr', {}, el('td', { colspan: '6' }, emptyState('The library has no sources yet.',
        'Sources appear after a reel is processed. With a notes folder, library.enabled must be true; stored artifacts can be imported:',
        [['reels-sync library import --dry-run', 'see what would be imported'], ['reels-sync library import', 'import stored artifacts (safe to repeat)']])))])));
    setStatus(data.total + ' sources');
  } catch (err) { showError(err); }
}

function renderTimeline(evidence, durationMs) {
  const timed = evidence.filter((e) => e.start_ms !== null && e.start_ms !== undefined);
  const span = Math.max(durationMs || 0, ...timed.map((e) => e.end_ms ?? e.start_ms), 1);
  const rows = MODALITIES.filter((m) => evidence.some((e) => e.modality === m)).map((m) => {
    const track = el('div', { class: 'tl-track' });
    for (const e of timed.filter((x) => x.modality === m)) {
      const seg = el('button', { class: 'tl-seg' + (e.end_ms === null || e.end_ms === undefined ? ' point' : '') + (evState.segment === e.evidence_id ? ' sel' : ''),
        title: ms(e.start_ms) + ' ' + clip(e.text, 80), 'aria-label': m + ' at ' + ms(e.start_ms) });
      seg.style.left = (100 * e.start_ms / span) + '%';
      if (e.end_ms !== null && e.end_ms !== undefined) seg.style.width = Math.max(0.4, 100 * (e.end_ms - e.start_ms) / span) + '%';
      seg.addEventListener('click', () => selectSegment(e.evidence_id));
      track.append(seg);
    }
    const untimed = evidence.filter((x) => x.modality === m && (x.start_ms === null || x.start_ms === undefined)).length;
    return el('div', { class: 'tl-row' }, el('span', { class: 'tl-label' }, m + (untimed ? ' (+' + untimed + ' untimed)' : '')), track);
  });
  $('e-timeline').replaceChildren(...rows, el('div', { class: 'tl-axis' }, el('span', {}, '0:00'), el('span', {}, ms(span))));
}

function renderSegments(evidence) {
  $('e-segments').replaceChildren(table(['Start', 'End', 'Modality', 'Timing', 'Producer', 'Text'], []));
  const tbody = $('e-segments').querySelector('tbody');
  for (const e of evidence) {
    const tr = el('tr', { class: 'clickable' + (evState.segment === e.evidence_id ? ' selected' : '') },
      el('td', { class: 'mono' }, ms(e.start_ms)), el('td', { class: 'mono' }, ms(e.end_ms)), el('td', {}, e.modality),
      el('td', {}, e.timing_source + (e.frame_pts_ms !== null && e.frame_pts_ms !== undefined ? ' (pts ' + ms(e.frame_pts_ms) + ')' : '')),
      el('td', {}, [e.producer, e.model].filter(Boolean).join(' / ')), el('td', { class: 'excerpt' }, clip(e.text)));
    tr.addEventListener('click', () => selectSegment(e.evidence_id));
    tbody.append(tr);
  }
}

async function selectSegment(id) {
  evState.segment = id;
  renderTimeline(evState.evidence, evState.duration);
  renderSegments(evState.evidence);
  try {
    const t = await api('/v1/library/evidence/' + encodeURIComponent(id));
    const ev = t.evidence;
    const runBtn = t.run ? el('button', {}, 'Open run') : null;
    if (runBtn) runBtn.addEventListener('click', () => loadRun(t.run.run_id));
    $('e-trace').replaceChildren(...[
      card('Segment', null, { id: ev.evidence_id, modality: ev.modality, time: ms(ev.start_ms) + (ev.end_ms !== null ? ' - ' + ms(ev.end_ms) : ''),
        timing: ev.timing_source, 'frame pts': ms(ev.frame_pts_ms), producer: ev.producer, model: ev.model, language: ev.language,
        confidence: ev.confidence, parents: (ev.parent_ids || []).join(', '), legacy: ev.legacy_id }),
      el('pre', { class: 'logs' }, ev.text),
      ev.deep_link ? el('p', {}, safeLink(ev.deep_link, 'Open at this time')) : null,
      card('Source', null, { id: t.source.source_id, platform: t.source.platform, url: t.source.canonical_url }),
      card('Captures', t.captures.length ? true : null, Object.fromEntries(t.captures.map((c, i) => [String(i + 1), c.client + ' at ' + c.captured_at]))
        ),
      card('Artifacts', null, Object.fromEntries(t.artifacts.map((a) => [a.artifact_id.slice(0, 16) + '…', 'v' + a.schema_version + ', #' + a.segment_order + (a.is_current ? ', current' : '')]))),
      card('Run', null, t.run ? { id: t.run.run_id, kind: t.run.kind, status: t.run.status, pipeline: t.run.pipeline_version, started: t.run.started_at } : { run: 'missing' }),
      runBtn,
      card('Cited by', t.cited_by.length ? true : null, Object.fromEntries(t.cited_by.map((c) => [c.item_id.slice(0, 14) + '…', c.title + ' (' + c.role + ', ' + c.review_status + ')']))),
    ].filter(Boolean));
  } catch (err) { showError(err); }
}

async function loadSource(sourceId) {
  evState.source = sourceId; evState.segment = null;
  try {
    const enc = encodeURIComponent(sourceId);
    const [src, runs] = await Promise.all([api('/v1/library/sources/' + enc), api('/v1/library/sources/' + enc + '/runs')]);
    evState.evidence = src.evidence; evState.duration = src.source.duration_ms;
    $('e-source').hidden = false; $('e-run').hidden = true;
    $('e-title').replaceChildren(safeLink(src.source.canonical_url, src.source.title || src.source.source_id));
    $('e-sub').textContent = [src.source.source_id, src.source.creator, src.source.duration_ms ? ms(src.source.duration_ms) : null,
      src.evidence.length + ' segments', src.items.length + ' items', src.artifact ? 'artifact v' + src.artifact.schema_version : 'no artifact'].filter(Boolean).join(' · ');
    $('e-trace').replaceChildren(el('span', { class: 'muted' }, 'Select a segment.'));
    renderTimeline(src.evidence, src.source.duration_ms);
    renderSegments(src.evidence);
    const tbody = el('tbody', {});
    for (const r of runs.runs) {
      const tr = el('tr', { class: 'clickable' }, el('td', { class: 'mono' }, r.started_at), el('td', {}, r.kind), el('td', {}, r.status),
        el('td', {}, r.extraction_mode || ''), el('td', { class: 'num' }, String(r.tokens_in + r.tokens_out)),
        el('td', { class: 'num' }, msTxt(r.duration_ms)), el('td', { class: 'num' }, usd(r.cost_micros)), el('td', { class: 'num' }, String(r.evidence_count)),
        el('td', { class: 'num' }, String(r.item_count)), el('td', { class: 'num' }, String(r.rejection_count)), el('td', { class: 'mono' }, r.run_id));
      tr.addEventListener('click', () => loadRun(r.run_id));
      tbody.append(tr);
    }
    $('e-runs').replaceChildren(el('table', {}, el('thead', {}, el('tr', {},
      ['Started', 'Kind', 'Status', 'Mode', 'Tokens', 'Duration', 'Cost', 'Evidence', 'Items', 'Rejections', 'Run'].map((h) => el('th', {}, h)))), tbody));
    loadSources();
  } catch (err) { showError(err); }
}

async function loadRun(runId) {
  try {
    const d = await api('/v1/library/runs/' + encodeURIComponent(runId));
    const r = d.run;
    $('e-run').hidden = false;
    $('e-run-title').textContent = 'Run ' + r.run_id;
    $('e-run-body').replaceChildren(
      el('div', { class: 'cards' },
        card('Run', r.status === 'committed' ? true : r.status === 'failed' ? false : null, { id: copyable(r.run_id), source: copyable(r.source_id),
          kind: r.kind, status: r.status, pipeline: r.pipeline_version,
          mode: r.extraction_mode, contract: r.contract_version, parent: r.parent_run_id, job: r.job_shortcode, lease: r.lease_token_fp, error: r.error }),
        card('Usage', 'info', { 'tokens in': r.tokens_in, 'tokens out': r.tokens_out, cost: usd(r.cost_micros),
          duration: r.duration_ms === null ? 'not recorded' : msTxt(r.duration_ms), started: r.started_at, finished: r.finished_at })),
      el('h3', {}, 'Stages'), table(['Stage', 'Time', 'Note', 'Detail'], stageRows(r.stages)),
      el('h3', {}, 'Artifacts'), table(['Artifact', 'Schema', 'Current', 'Path'], d.artifacts.map((a) => [a.artifact_id, a.schema_version, a.is_current ? 'yes' : '', a.storage_path])),
      el('h3', {}, 'Items'), table(['Item', 'Kind', 'Title', 'Review', 'Lifecycle'], d.items.map((i) => [i.item_id, i.kind, i.title, i.review_status, i.lifecycle])),
      el('h3', {}, 'Rejections'), table(['#', 'Reason', 'Detail'], d.rejections.map((x) => [x.candidate_index, x.reason, x.detail || ''])));
    $('e-run').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (err) { showError(err); }
}

let sandboxTools = false;
async function loadQueuePanel() {
  try {
    const t = await api('/v1/tasks');
    applyWriteApi(t.write_api);
    sandboxTools = Boolean(t.sandbox_tools);
  } catch { /* loadQueue reports auth errors */ }
  return loadQueue();
}

// ------------------------------------------------------------------ Sandbox fault and lease injection (S7)
async function renderSandbox(job) {
  $('q-sandbox').hidden = !sandboxTools;
  if (!sandboxTools) return;
  $('q-expire').disabled = !writeApi || job.status !== 'processing' || !job.lease_token_fp;
  $('q-retry-now').disabled = !writeApi || job.status !== 'pending' || !(job.retry_in_seconds > 0);
  try {
    const f = await api('/v1/sandbox/faults');
    const mine = f.faults[job.shortcode] || [];
    const others = Object.keys(f.faults).filter((k) => k !== job.shortcode).length;
    $('q-faults').textContent = (mine.length ? 'Scripted for this job: ' + mine.map((e) => e.outcome + (e.delay_ms ? ' ' + e.delay_ms + ' ms' : '')).join(', ')
      : 'Nothing scripted for this job.') + (others ? ' ' + others + ' other job(s) have scripted faults.' : '');
  } catch (err) { $('q-faults').textContent = err.message; }
}

async function sandboxPost(path, payload, done) {
  const sc = $('q-requeue').dataset.shortcode;
  let message = done; let failed = false;
  try { await api(path, payload); } catch (err) { message = err.message; failed = true; }
  await Promise.all([loadJob(sc), loadQueue()]);
  setStatus(message, failed);
}
// ------------------------------------------------------------------ Setup wizard
// The draft (never the keys) is kept in this browser so setup can be left and resumed. Keys live only in the
// password fields until they are saved, and the server never sends one back.
const DRAFT_KEY = 'reels-wiki-setup-draft';
const KEY_TESTS = { GROQ_API_KEY: 'groq', GEMINI_API_KEY: 'gemini' };
const wiz = { step: 1, draft: null, state: null, creds: [], saving: false, done: false };

function defaultDraft() {
  return {
    mode: 'quick',
    storage: { kind: 'library', library_path: '', notes_path: '', library_enabled: true },
    providers: { synthesis: 'groq', fallback: 'none', whisper: 'groq', vision: false, ollama_base_url: 'http://localhost:11434/v1', ollama_model: 'llama3.1:8b',
      custom_name: 'openrouter', custom_preset: 'openrouter', custom_base_url: '', custom_model: '', custom_api_key_env: '' },
    ai: null,
    integrations: { studio_write_api: false, mcp_write_tools: false, obsidian_backlinks: false },
    telegram: false, sandbox_path: '',
  };
}

const radioValue = (name) => (document.querySelector('input[name=' + name + ']:checked') || {}).value;
const setRadio = (name, value) => { const r = document.querySelector('input[name=' + name + '][value="' + value + '"]'); if (r) r.checked = true; };

function readForm() {
  const d = wiz.draft;
  d.mode = radioValue('w-mode') || 'quick';
  d.storage.kind = radioValue('w-storage') || 'library';
  d.storage.library_path = $('w-lib').value.trim();
  d.storage.notes_path = $('w-notes').value.trim();
  d.storage.library_enabled = $('w-libdb').checked;
  d.sandbox_path = $('w-sandbox').value.trim();
  Object.assign(d.providers, { synthesis: $('w-syn').value, fallback: $('w-fallback').value, whisper: $('w-whisper').value,
    vision: $('w-vision').checked, ollama_base_url: $('w-ollama-url').value.trim(), ollama_model: $('w-ollama-model').value.trim() });
  const preset = $('w-custom-preset').value;
  Object.assign(d.providers, { custom_preset: preset || null, custom_name: preset || $('w-custom-name').value.trim().toLowerCase() || 'custom',
    custom_base_url: $('w-custom-url').value.trim(), custom_model: $('w-custom-model').value.trim(), custom_api_key_env: $('w-custom-env').value.trim() });
  Object.assign(d.integrations, { studio_write_api: $('w-writeapi').checked, mcp_write_tools: $('w-mcpwrite').checked,
    obsidian_backlinks: $('w-backlinks').checked });
  d.telegram = $('w-tg').checked;
  if (d.mode === 'quick') { d.providers.fallback = 'none'; if (d.storage.kind === 'custom') d.storage.kind = 'library'; }
}

function fillForm() {
  const d = wiz.draft;
  setRadio('w-mode', d.mode); setRadio('w-storage', d.storage.kind);
  $('w-lib').value = d.storage.library_path || ''; $('w-notes').value = d.storage.notes_path || '';
  $('w-libdb').checked = d.storage.library_enabled !== false; $('w-sandbox').value = d.sandbox_path || '';
  $('w-syn').value = d.providers.synthesis; $('w-fallback').value = d.providers.fallback; $('w-whisper').value = d.providers.whisper;
  $('w-vision').checked = !!d.providers.vision; $('w-ollama-url').value = d.providers.ollama_base_url || ''; $('w-ollama-model').value = d.providers.ollama_model || '';
  const known = [...$('w-custom-preset').options].some((o) => o.value && o.value === d.providers.custom_preset);
  $('w-custom-preset').value = known ? d.providers.custom_preset : (d.providers.custom_name && [...$('w-custom-preset').options].some((o) => o.value === d.providers.custom_name) ? d.providers.custom_name : '');
  $('w-custom-name').value = $('w-custom-preset').value ? '' : (d.providers.custom_name || '');
  $('w-custom-url').value = d.providers.custom_base_url || ''; $('w-custom-model').value = d.providers.custom_model || '';
  $('w-custom-env').value = d.providers.custom_api_key_env || '';
  $('w-writeapi').checked = !!d.integrations.studio_write_api; $('w-mcpwrite').checked = !!d.integrations.mcp_write_tools;
  $('w-backlinks').checked = !!d.integrations.obsidian_backlinks; $('w-tg').checked = !!d.telegram;
}

function persistDraft() {
  try { localStorage.setItem(DRAFT_KEY, JSON.stringify({ step: wiz.step, draft: wiz.draft })); } catch { /* storage full or blocked */ }
}

const blankToNull = (v) => (typeof v === 'string' && v.trim() === '' ? null : v);
function payload(withSecrets) {
  const d = wiz.draft;
  const out = {
    mode: d.mode, sandbox_path: blankToNull(d.sandbox_path),
    storage: { kind: d.storage.kind, library_path: blankToNull(d.storage.library_path), notes_path: blankToNull(d.storage.notes_path), library_enabled: d.storage.library_enabled },
    providers: { ...d.providers }, integrations: { ...d.integrations }, ai: d.ai || null,
  };
  if (withSecrets) {
    const v = (id) => { const n = $(id); return n && n.value.trim() ? n.value.trim() : null; };
    out.secrets = { groq_api_key: v('w-key-GROQ_API_KEY'), gemini_api_key: v('w-key-GEMINI_API_KEY'),
      telegram_bot_token: d.telegram ? v('w-tg-token') : null, telegram_allowed_chat_id: d.telegram ? v('w-tg-chat') : null,
      custom_api_key: customKeyEnv() ? v('w-key-' + customKeyEnv()) : null };
  }
  return out;
}

// The key variable of the "Other provider" choice: the one credential that is not a built-in wizard key.
const BUILTIN_KEYS = new Set(['GROQ_API_KEY', 'GEMINI_API_KEY', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_ALLOWED_CHAT_ID']);
function customKeyEnv() {
  if (!wiz.draft || wiz.draft.providers.synthesis !== 'custom') return null;
  const c = (wiz.creds || []).find((x) => !BUILTIN_KEYS.has(x.key));
  return c ? c.key : null;
}

const skipped = (n) => wiz.draft.mode === 'sandbox' && (n === 4 || n === 5);

function renderSteps() {
  for (const li of document.querySelectorAll('#w-steps li')) {
    const n = Number(li.dataset.step);
    li.className = n === wiz.step ? 'current' : skipped(n) ? 'skipped' : n < wiz.step ? 'done' : '';
    if (n === wiz.step) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
  }
  for (const s of document.querySelectorAll('.w-step')) s.hidden = Number(s.dataset.step) !== wiz.step;
  $('w-back').disabled = wiz.step === 1 || wiz.saving;
  $('w-next').hidden = wiz.step === 6;
  $('w-next').disabled = wiz.saving;
  const adv = wiz.draft.mode === 'advanced';
  for (const n of document.querySelectorAll('[data-advanced]')) n.hidden = !adv;
  renderStorageFields(); renderIntegrations();
}

function renderState() {
  const st = wiz.state;
  if (!st) return;
  const box = $('w-state');
  const lines = [];
  let cls = 'ok', title;
  if (st.status === 'fresh') {
    cls = ''; title = 'New installation. Settings will be saved to ' + st.config_path + '.';
    if (st.default_library && st.default_library.exists) lines.push('Existing data found in ' + st.default_library.path + ' (' + st.default_library.artifacts + ' artifacts). Choosing that folder keeps it; nothing is deleted.');
  } else if (st.status === 'invalid') {
    cls = 'bad'; title = 'The configuration at ' + st.config_path + ' does not load. The wizard can replace it; a backup is kept.';
    lines.push(st.config_error || '');
  } else if (st.status === 'incomplete') {
    cls = 'warn'; title = 'Setup is incomplete. The settings below are loaded from ' + st.config_path + '.';
    for (const m of st.missing) lines.push('Missing ' + m.item + (m.detail ? ': ' + m.detail : ''));
  } else {
    title = 'reels-wiki is set up (' + st.config_path + '). Change anything and save; the current file is backed up first.';
    if (st.data) lines.push('Library: ' + st.data.path + ' · ' + st.data.artifacts + ' artifacts' + (st.data.library_db ? ' · library database present' : ''));
  }
  box.className = 'w-state ' + cls;
  box.replaceChildren(el('strong', {}, title), ...(lines.filter(Boolean).length ? [el('ul', {}, lines.filter(Boolean).map((t) => el('li', {}, t)))] : []));
  $('w-readonly').hidden = !!st.can_save;
}

function renderStorageFields() {
  const d = wiz.draft;
  const sandboxMode = d.mode === 'sandbox';
  $('w-storage-normal').hidden = sandboxMode; $('w-storage-sandbox').hidden = !sandboxMode;
  const k = radioValue('w-storage') || d.storage.kind;
  const vault = k === 'obsidian' || k === 'markdown';
  $('w-notes-wrap').hidden = !(vault || (k === 'custom'));
  $('w-notes-wrap').firstChild.textContent = k === 'obsidian' ? 'Obsidian vault folder (must exist) ' : k === 'custom' ? 'Notes folder (optional) ' : 'Markdown notes folder ';
  $('w-lib-wrap').hidden = vault && d.mode !== 'advanced';
  $('w-lib-note').textContent = vault ? '(optional; defaults to the notes folder)' : '';
  $('w-lib').placeholder = vault ? 'same as the notes folder' : '~/reels-wiki-library';
  $('w-libdb-wrap').hidden = !(vault || (k === 'custom' && $('w-notes').value.trim()));
  renderWhere(k);
}

function renderWhere(kind) {
  const d = wiz.draft;
  if (d.mode === 'sandbox') { $('w-where').replaceChildren(); return; }
  const notes = $('w-notes').value.trim();
  const lib = $('w-lib').value.trim() || ((kind === 'obsidian' || kind === 'markdown') && notes ? notes : '~/reels-wiki-library');
  const rows = {
    'Captures': lib + '/inbox/reels-queue.jsonl',
    'SQLite databases': lib + '/sources/library.sqlite (knowledge), ' + lib + '/sources/.reels_queue.sqlite (queue)',
    'Artifacts (transcripts, evidence)': lib + '/sources/reels/<id>.json',
    'Generated notes': notes ? notes + '/<folder>/<slug>.md' : 'none: knowledge items live in the library',
    'Config and keys': wiz.state ? wiz.state.config_path + ' and .env beside it' : '',
  };
  $('w-where').replaceChildren(el('dl', {}, Object.entries(rows).flatMap(([k, v]) => [el('dt', {}, k), el('dd', { class: 'mono' }, v)])));
}

function renderIntegrations() {
  const d = wiz.draft;
  const k = d.storage.kind;
  const vault = k === 'obsidian' || k === 'markdown' || (k === 'custom' && d.storage.notes_path);
  $('w-obs-text').textContent = vault ? 'Notes go to ' + (d.storage.notes_path || 'your notes folder') + '. Install the reels-wiki Obsidian plugin from obsidian-plugin/ to capture from Obsidian.'
    : 'Not used: you chose the Knowledge Library only. Pick a vault in the Storage step to write notes.';
  $('w-backlinks-wrap').hidden = !vault;
  $('w-tg-fields').hidden = !$('w-tg').checked;
  const cfgPath = wiz.state ? wiz.state.config_path : '~/.config/reels-wiki/config.yaml';
  $('w-mcp-snippet').textContent = JSON.stringify({ mcpServers: { 'reels-wiki': { command: 'reels-wiki-mcp', env: { REELS_WIKI_CONFIG: cfgPath } } } }, null, 2);
}

function showFieldErrors(errors) {
  for (const n of document.querySelectorAll('.w-err')) n.textContent = '';
  for (const n of document.querySelectorAll('#panel-setup input.invalid')) n.classList.remove('invalid');
  let other = [];
  for (const e of errors || []) {
    const slot = document.querySelector('.w-err[data-for="' + e.field + '"]');
    if (slot) { slot.textContent = e.message; const input = slot.parentElement.querySelector('input'); if (input) input.classList.add('invalid'); }
    else other.push(e.field + ': ' + e.message);
  }
  return other;
}

function renderDiagnostics(diag) {
  const group = (required) => el('div', { class: 'w-checks' }, diag.checks.filter((c) => c.required === required).map((c) =>
    el('div', { class: 'w-check' }, el('span', { class: 'pill ' + (c.ok ? 'ok' : required ? 'bad' : 'na') }, c.ok ? 'OK' : required ? 'FAIL' : 'missing'),
      el('strong', {}, c.label), c.detail ? el('span', { class: 'detail' }, c.detail) : null, c.fix ? el('span', { class: 'fix' }, 'Fix: ' + c.fix) : null)));
  $('w-diag').replaceChildren(el('h4', {}, 'Required'), group(true), el('h4', {}, 'Optional'), group(false),
    diag.required_failures ? el('p', { class: 'hint' }, diag.required_failures + ' required check(s) failed. You can continue, but processing will not work until they are fixed.') : null);
}

async function runDiagnostics() {
  $('w-diag').replaceChildren(el('span', { class: 'spin' }), ' Checking...');
  try { renderDiagnostics(await api('/v1/setup/diagnostics')); } catch (err) { $('w-diag').replaceChildren(el('p', { class: 'hint' }, err.message)); }
}

async function validate(withSecrets) {
  const res = await api('/v1/setup/validate', { draft: payload(withSecrets) });
  return res.validation;
}

function renderKeys() {
  const rows = wiz.creds.filter((c) => c.key in KEY_TESTS || c.key === customKeyEnv());
  const keep = {};
  for (const n of document.querySelectorAll('#w-keys input')) keep[n.id] = n.value;
  $('w-keys').replaceChildren(...(rows.length ? rows.map((c) => {
    const input = el('input', { id: 'w-key-' + c.key, type: 'password', autocomplete: 'new-password', spellcheck: 'false',
      placeholder: c.set ? 'stored; leave blank to keep' : 'paste the key', 'aria-label': c.key });
    input.value = keep['w-key-' + c.key] || '';
    const out = el('span', { class: 'muted' });
    const btn = el('button', { type: 'button' }, 'Test connection');
    btn.addEventListener('click', () => testProvider(KEY_TESTS[c.key] || 'custom', input.value.trim(), out, btn));
    return el('div', { class: 'w-key' },
      el('div', {}, el('strong', { class: 'mono' }, c.key), ' ', el('span', { class: 'pill ' + (c.required ? 'bad' : 'na') }, c.required ? 'required' : 'optional'),
        ' ', el('span', { class: 'pill ' + (c.set ? 'ok' : 'na') }, c.set ? 'stored' : 'not set')),
      input, el('div', { class: 'w-test' }, btn, out), el('span', { class: 'why' }, 'Used for: ' + c.reasons.join('; ') + '.'));
  }) : [el('p', { class: 'muted' }, 'No API key is needed for this choice.')]));
  $('w-ollama').hidden = !(wiz.draft.providers.synthesis === 'ollama' || wiz.draft.providers.fallback === 'ollama');
  renderCustom();
}

const WIZ_PRESET_URLS = { openrouter: 'https://openrouter.ai/api/v1', qwen: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
  openai: 'https://api.openai.com/v1', mistral: 'https://api.mistral.ai/v1', deepseek: 'https://api.deepseek.com/v1',
  together: 'https://api.together.xyz/v1', lmstudio: 'http://localhost:1234/v1', vllm: 'http://localhost:8000/v1' };
function renderCustom() {
  const on = wiz.draft.providers.synthesis === 'custom';
  $('w-custom').hidden = !on;
  if (!on) return;
  const preset = $('w-custom-preset').value;
  $('w-custom-name-wrap').hidden = !!preset;
  $('w-custom-url-note').textContent = preset ? '(blank: ' + WIZ_PRESET_URLS[preset] + ')' : '';
  $('w-custom-url').placeholder = preset ? WIZ_PRESET_URLS[preset] : 'https://host/v1';
}

async function refreshKeys() {
  readForm();
  try { const v = await validate(false); wiz.creds = v.credentials || []; renderKeys(); showFieldErrors(v.errors); }
  catch (err) { showError(err); }
}

async function testProvider(provider, key, out, btn) {
  if (wiz.state && wiz.state.mock) { out.textContent = 'off in the mock sandbox (no network calls)'; return; }
  out.className = 'muted'; out.replaceChildren(el('span', { class: 'spin' }), ' testing...'); if (btn) btn.disabled = true;
  try {
    const body = { provider };
    if (provider === 'ollama') body.ollama_base_url = $('w-ollama-url').value.trim(); else if (key) body.api_key = key;
    if (provider === 'custom') { readForm(); body.custom = Object.fromEntries(Object.entries(wiz.draft.providers).filter(([k]) => k.startsWith('custom_')).map(([k, x]) => [k, x || ''])); }
    const r = await api('/v1/setup/providers/test', body);
    out.className = r.ok ? 'ok' : 'bad';
    out.textContent = r.ok ? 'Connected' + (r.models !== null ? ', ' + r.models + ' models' : '') + ' (' + r.detail + ')' : 'Failed: ' + r.detail;
  } catch (err) { out.className = 'bad'; out.textContent = err.message; }
  finally { if (btn) btn.disabled = false; }
}

function renderReview(v) {
  const d = wiz.draft;
  const rows = { 'Setup mode': d.mode };
  if (d.mode === 'sandbox') {
    rows['Sandbox folder'] = v.sandbox_path || '';
    rows['After saving'] = 'the Studio restarts in mock mode on synthetic reels; your real setup is unchanged';
  } else {
    rows['Config file'] = v.config_path; rows['Keys file'] = v.env_path;
    rows['Storage'] = { library: 'Knowledge Library only', obsidian: 'Obsidian vault + library', markdown: 'Markdown folder + library', custom: 'Custom location' }[d.storage.kind];
    const syn = d.providers.synthesis === 'custom' ? d.providers.custom_name + ':' + d.providers.custom_model : d.providers.synthesis;
    rows['Writes notes and items'] = syn + (d.providers.fallback !== 'none' ? ' (fallback ' + d.providers.fallback + ')' : '');
    rows['Audio transcription'] = d.providers.whisper; rows['Frame reading'] = d.providers.vision ? 'Gemini' : 'off';
    rows['Integrations'] = [d.integrations.studio_write_api && 'Studio changes', d.integrations.mcp_write_tools && 'MCP write tools',
      d.integrations.obsidian_backlinks && 'backlinks', d.telegram && 'Telegram'].filter(Boolean).join(', ') || 'none';
  }
  const parts = [el('div', { class: 'w-review' }, el('dl', {}, Object.entries(rows).flatMap(([k, val]) => [el('dt', {}, k), el('dd', {}, val)])))];
  if (v.credentials && v.credentials.length) {
    parts.push(el('h4', {}, 'Keys'), table(['Key', 'Needed', 'Status'], v.credentials.map((c) => [c.key, c.required ? 'required' : 'optional', c.set ? 'set' : 'not set'])));
  }
  for (const w of v.warnings || []) parts.push(el('p', { class: 'hint' }, w));
  if (v.config_preview) parts.push(el('details', {}, el('summary', {}, 'config.yaml that will be saved (no secrets)'), el('pre', {}, v.config_preview)));
  $('w-review').replaceChildren(...parts);
  $('w-overwrite-wrap').hidden = !(d.mode !== 'sandbox' && wiz.state && wiz.state.config_exists);
  $('w-save').disabled = !v.ok || !(wiz.state && wiz.state.can_save) || wiz.saving;
  $('w-save-note').textContent = !(wiz.state && wiz.state.can_save) ? 'Saving is disabled here (see the note above).' : '';
}

async function goTo(step) {
  wiz.step = step; persistDraft(); renderSteps();
  if (step === 2) runDiagnostics();
  if (step === 4) refreshKeys();
  if (step === 6) {
    $('w-report').replaceChildren(); $('w-review').replaceChildren(el('span', { class: 'spin' }), ' Validating...');
    try { renderReview(await validate(true)); } catch (err) { $('w-review').replaceChildren(el('p', { class: 'hint' }, err.message)); }
  }
}

async function next() {
  readForm(); persistDraft();
  let target = wiz.step + 1;
  while (skipped(target)) target++;
  if (wiz.step === 3 || wiz.step === 4 || wiz.step === 5) {
    $('w-nav-note').replaceChildren(el('span', { class: 'spin' }), ' checking...');
    try {
      const v = await validate(true);
      const prefix = wiz.step === 3 ? (wiz.draft.mode === 'sandbox' ? 'sandbox_path' : 'storage.') : wiz.step === 4 ? 'providers.|secrets.groq|secrets.gemini|secrets.custom' : 'secrets.telegram';
      const mine = (v.errors || []).filter((e) => prefix.split('|').some((p) => e.field.startsWith(p)));
      const other = showFieldErrors(mine);
      $('w-nav-note').textContent = other.join('; ');
      if (mine.length) return;
    } catch (err) { $('w-nav-note').textContent = err.message; return; }
    $('w-nav-note').textContent = '';
  }
  goTo(Math.min(target, 6));
}

function back() {
  let target = wiz.step - 1;
  while (target > 1 && skipped(target)) target--;
  goTo(Math.max(target, 1));
}

function report(kind, title, rows) {
  return el('div', { class: 'result ' + kind }, el('strong', {}, title),
    rows && rows.length ? el('ul', {}, rows.filter(Boolean).map((r) => el('li', {}, r))) : null);
}

async function waitForRestart(wantSetupMode) {
  for (let i = 0; i < 40; i++) {
    await new Promise((r) => setTimeout(r, 500));
    try {
      const res = await fetch('/health', { cache: 'no-store' });
      if (res.ok) { const h = await res.json(); if ((h.setup_mode === true) === wantSetupMode) return true; }
    } catch { /* restarting */ }
  }
  return false;
}

async function saveSetup() {
  readForm();
  wiz.saving = true; renderSteps(); $('w-save').disabled = true;
  $('w-report').replaceChildren(el('p', {}, el('span', { class: 'spin' }), ' Saving...'));
  let res;
  try {
    res = await api('/v1/setup/apply', { draft: payload(true), overwrite: $('w-overwrite').checked,
      expected_config_sha256: wiz.state ? wiz.state.config_sha256 : null });
  } catch (err) {
    wiz.saving = false; renderSteps(); $('w-save').disabled = false;
    const b = err.body || {};
    if (b.reason === 'exists') { $('w-overwrite-wrap').hidden = false; $('w-overwrite').focus(); }
    if (b.reason === 'changed') { wiz.state = await api('/v1/setup/state'); renderState(); }
    const other = b.errors ? showFieldErrors(b.errors) : [];
    $('w-report').replaceChildren(report('invalid', err.message, other.length ? other : (b.errors || []).map((e) => e.field + ': ' + e.message)));
    return;
  }
  for (const n of document.querySelectorAll('#panel-setup input[type=password]')) n.value = '';
  try { localStorage.removeItem(DRAFT_KEY); } catch { /* ignore */ }
  const done = [];
  if (res.mode === 'sandbox') done.push('Sandbox ready at ' + res.sandbox_path + ' (' + res.seeded.enqueued + ' synthetic reels queued).');
  else {
    done.push(res.config_written ? 'Saved ' + res.state.config_path : 'Configuration unchanged (already saved).');
    if (res.config_backup) done.push('Previous config backed up to ' + res.config_backup);
    if (res.env.written) done.push('Keys saved to .env: ' + res.env.keys.join(', ') + (res.env.backup ? ' (previous .env backed up)' : ''));
    for (const c of res.created) done.push('Created ' + c);
  }
  $('w-report').replaceChildren(report('enqueued', 'Setup saved', done));
  if (res.reloading) {
    $('w-report').append(el('p', {}, el('span', { class: 'spin' }), ' Restarting the Studio on the new settings...'));
    const up = await waitForRestart(false);
    if (!up) { $('w-report').append(report('invalid', 'The Studio did not come back. Check the terminal running reels-sync studio.')); wiz.saving = false; return; }
  } else if (res.restart_required) {
    $('w-report').append(report('duplicate', 'Restart the server to use the new settings.', ['Stop it with Ctrl+C and start reels-sync studio again.']));
  }
  if (res.mode !== 'sandbox') await runVerify();
  wiz.saving = false; wiz.done = true;
  const open = el('button', { type: 'button', class: 'primary' }, 'Open the Studio');
  open.addEventListener('click', () => { location.hash = ''; location.reload(); });
  $('w-report').append(el('div', { class: 'row' }, open));
}

async function runVerify() {
  const slot = el('div', {}, el('span', { class: 'spin' }), ' Verifying: diagnostics and an offline sample run...');
  $('w-report').append(slot);
  try {
    const v = await api('/v1/setup/verify', {});
    const st = v.state;
    const rows = ['Configuration: ' + st.status + (st.missing.length ? ' (missing ' + st.missing.map((m) => m.item).join(', ') + ')' : '')];
    if (v.doctor) rows.push('Doctor: Python ' + (v.doctor.python.ok ? 'OK' : 'FAIL') + ', FFmpeg ' + (v.doctor.ffmpeg.ok ? 'found' : 'not found') +
      ', API key for ' + v.doctor.api_keys.primary_provider + ' ' + (v.doctor.api_keys.ok ? 'set' : 'missing'));
    if (v.sample) rows.push('Offline sample pipeline: ' + (v.sample.ok ? 'processed "' + v.sample.title + '" into ' + v.sample.items + ' knowledge items in ' + v.sample.ms + ' ms' : 'failed: ' + v.sample.detail));
    slot.replaceChildren(report(v.ok ? 'enqueued' : 'duplicate', v.ok ? 'Everything checks out' : 'Saved, with items to finish', rows));
  } catch (err) { slot.replaceChildren(report('invalid', 'Verification failed: ' + err.message)); }
}

async function loadSetup() {
  try {
    wiz.state = await api('/v1/setup/state');
  } catch (err) { showError(err); return; }
  if (!wiz.draft) {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null'); } catch { saved = null; }
    wiz.draft = Object.assign(defaultDraft(), wiz.state.draft || {}, saved ? saved.draft : {});
    for (const k of ['storage', 'providers', 'integrations']) wiz.draft[k] = Object.assign(defaultDraft()[k], (wiz.state.draft || {})[k] || {}, saved && saved.draft ? saved.draft[k] : {});
    wiz.draft.ai = (wiz.state.draft || {}).ai || null; // the saved ai: section, never edited by the wizard except "Other provider"
    wiz.step = saved && saved.step && !wiz.done ? Math.min(Math.max(1, saved.step), 6) : 1;
    if (saved) setStatus('Resumed your setup where you left it.');
  }
  fillForm(); renderState(); goTo(wiz.step);
}

function exitSetup() {
  readForm(); persistDraft();
  if (document.body.classList.contains('setup-only')) setStatus('Progress saved in this browser. Run reels-sync studio again to continue; keys you typed were not kept.');
  else showPanel('diagnostics');
}

function bindSetup() {
  $('w-next').addEventListener('click', next);
  $('w-back').addEventListener('click', back);
  $('w-save').addEventListener('click', saveSetup);
  $('w-exit').addEventListener('click', exitSetup);
  $('w-recheck').addEventListener('click', runDiagnostics);
  for (const r of document.querySelectorAll('input[name=w-mode]')) r.addEventListener('change', () => { readForm(); persistDraft(); renderSteps(); });
  for (const r of document.querySelectorAll('input[name=w-storage]')) r.addEventListener('change', () => { readForm(); persistDraft(); renderStorageFields(); });
  for (const id of ['w-lib', 'w-notes']) $(id).addEventListener('input', (ev) => {
    ev.target.classList.remove('invalid');
    const slot = ev.target.parentElement.querySelector('.w-err'); if (slot) slot.textContent = '';
    readForm(); renderStorageFields();
  });
  for (const id of ['w-syn', 'w-fallback', 'w-whisper', 'w-vision']) $(id).addEventListener('change', () => { refreshKeys(); persistDraft(); });
  $('w-tg').addEventListener('change', () => { readForm(); renderIntegrations(); persistDraft(); });
  $('panel-setup').querySelector('[data-test="custom"]').addEventListener('click', (ev) => {
    const env = customKeyEnv(); const k = env && $('w-key-' + env) ? $('w-key-' + env).value.trim() : '';
    testProvider('custom', k, $('panel-setup').querySelector('[data-test-out="custom"]'), ev.target);
  });
  $('panel-setup').querySelector('[data-test="ollama"]').addEventListener('click', (ev) =>
    testProvider('ollama', null, $('panel-setup').querySelector('[data-test-out="ollama"]'), ev.target));
  for (const id of ['w-writeapi', 'w-mcpwrite', 'w-backlinks', 'w-libdb', 'w-sandbox', 'w-ollama-url', 'w-ollama-model', 'w-custom-url', 'w-custom-model', 'w-custom-name']) $(id).addEventListener('change', () => { readForm(); persistDraft(); });
  for (const id of ['w-custom-preset', 'w-custom-env']) $(id).addEventListener('change', () => { readForm(); persistDraft(); renderCustom(); refreshKeys(); });
}

// First call after the token is known: a server without a usable config runs only the wizard.
async function bootstrap() {
  try {
    const st = await api('/v1/setup/state');
    wiz.state = st;
    if (st.setup_mode) {
      document.body.classList.add('setup-only');
      $('mode').textContent = 'setup';
      showPanel('setup');
      return;
    }
    studioMock = !!st.mock;
    if (st.mock) { $('mode').textContent = 'MOCK · sandbox'; $('mode').classList.add('mock'); }
    else if (st.summary) $('mode').textContent = st.summary.vault_path ? 'notes folder + library' : 'library only';
    const banner = $('setup-banner');
    if (st.status !== 'complete' && !st.mock) {
      const link = el('button', { type: 'button' }, 'Open the setup wizard');
      link.addEventListener('click', () => showPanel('setup'));
      banner.replaceChildren('Setup is ' + st.status + ': ' + (st.missing.map((m) => m.item).join(', ') || st.config_error || '') + ' ', link);
      banner.hidden = false;
    } else banner.hidden = true;
  } catch (err) {
    showError(err);
    return;
  }
  showPanel(currentPanel);
}

const PANELS = new Map(Object.entries({ setup: loadSetup, config: loadConfigPanel, ai: loadAiPanel, diagnostics: loadDiagnostics, queue: loadQueuePanel, evidence: loadSources, capture: loadCapture, processing: loadTasks, review: loadReview, search: loadSearchPanel }));
let currentPanel = 'diagnostics';
function showPanel(name) {
  // A Map, not a plain object: names such as 'toString' from the address bar must not resolve to a function.
  const load = PANELS.get(name) || PANELS.get('diagnostics');
  if (!PANELS.has(name)) name = 'diagnostics';
  currentPanel = name;
  for (const b of document.querySelectorAll('#nav button[data-panel]')) {
    b.classList.toggle('active', b.dataset.panel === name);
    if (b.dataset.panel === name) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  }
  for (const sec of document.querySelectorAll('section.panel')) sec.hidden = sec.id !== 'panel-' + name;
  renderHelp(name);
  // Deep link: the address keeps the open panel (#queue, #review...), so a reload or a shared link lands here.
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  document.title = $('panel-' + name).querySelector('h2').textContent + ' · reels-wiki Studio';
  load();
}

function init() {
  $('auth').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const t = $('token').value.trim();
    if (t) sessionStorage.setItem(TOKEN_KEY, t);
    $('token').value = '';
    bootstrap();
  });
  $('forget').addEventListener('click', () => { sessionStorage.removeItem(TOKEN_KEY); setStatus('Token forgotten.'); });
  $('refresh').addEventListener('click', loadDiagnostics);
  $('deep').addEventListener('change', loadDiagnostics);
  $('loglevel').addEventListener('change', () => loadLogs(true).catch((e) => showError(e)));
  for (const b of document.querySelectorAll('#nav button[data-panel]')) b.addEventListener('click', () => showPanel(b.dataset.panel));
  $('q-refresh').addEventListener('click', loadQueue);
  $('e-refresh').addEventListener('click', loadSources);
  $('q-auto').addEventListener('change', (ev) => setAutoRefresh(ev.target.checked));
  $('q-prev').addEventListener('click', () => { queueState.offset = Math.max(0, queueState.offset - PAGE); loadQueue(); });
  $('q-next').addEventListener('click', () => { queueState.offset += PAGE; loadQueue(); });
  $('q-requeue').addEventListener('submit', requeueJob);
  $('q-fault').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const sc = $('q-requeue').dataset.shortcode;
    const outcome = $('q-fault-outcome').value;
    const payload = { shortcode: sc, outcome, times: Number($('q-fault-times').value || 1) };
    if (outcome === 'slow') payload.delay_ms = Number($('q-fault-delay').value || 0);
    sandboxPost('/v1/sandbox/faults', payload, 'Scripted ' + outcome + ' for ' + sc + '.');
  });
  $('q-fault-clear').addEventListener('click', () => sandboxPost('/v1/sandbox/faults', { clear: true }, 'Scripted faults cleared.'));
  $('q-expire').addEventListener('click', () => {
    const sc = $('q-requeue').dataset.shortcode;
    sandboxPost('/v1/sandbox/leases/' + encodeURIComponent(sc) + '/expire', {}, 'Lease of ' + sc + ' expired; the worker will lose its next write.');
  });
  $('q-retry-now').addEventListener('click', () => {
    const sc = $('q-requeue').dataset.shortcode;
    sandboxPost('/v1/sandbox/jobs/' + encodeURIComponent(sc) + '/retry-now', {}, 'Retry of ' + sc + ' is due now.');
  });
  $('c-form').addEventListener('submit', (ev) => { ev.preventDefault(); doCapture(true); });
  $('c-enqueue').addEventListener('click', () => doCapture(false));
  $('p-refresh').addEventListener('click', loadTasks);
  $('p-process').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const limit = $('p-limit').value === '' ? null : Number($('p-limit').value);
    startTask({ kind: 'process', limit, retry_failed: $('p-retry').checked, force: $('p-force').checked });
  });
  $('p-reprocess').addEventListener('submit', (ev) => {
    ev.preventDefault();
    startTask($('p-all').checked ? { kind: 'reprocess', all: true } : { kind: 'reprocess', shortcode: $('p-sc').value.trim() });
  });
  $('r-refresh').addEventListener('click', loadReview);
  $('r-lifecycle').addEventListener('change', () => { reviewState.offset = 0; loadReview(); });
  $('r-prev').addEventListener('click', () => { reviewState.offset = Math.max(0, reviewState.offset - PAGE); loadReview(); });
  $('r-next').addEventListener('click', () => { reviewState.offset += PAGE; loadReview(); });
  $('r-accept').addEventListener('click', () => reviewAction('accept'));
  $('r-reject').addEventListener('click', () => reviewAction('reject'));
  $('r-restore').addEventListener('click', () => reviewAction('restore'));
  $('r-edit').addEventListener('submit', submitEdit);
  $('s-form').addEventListener('submit', runSearch);
  $('s-probe').addEventListener('submit', runProbe);
  $('s-gate').addEventListener('click', runGate);
  applyWriteApi(false);
  bindSetup();
  initAiPanel({ el, $, api, setStatus, showError, errorBox, table, loading, pill, card, waitForRestart });
  $('w-config').addEventListener('click', () => { readForm(); persistDraft(); showPanel('config'); });
  initConfigPanel({ el, $, api, setStatus, showError, errorBox, copyable, table, loading, waitForRestart, showPanel,
    hasPanel: (name) => PANELS.has(name) });
  // reels-sync studio prints the page URL with #token=...; the fragment never reaches the server or its logs.
  const m = location.hash.match(/^#token=([A-Za-z0-9_\-.~]{8,256})$/);
  if (m) { sessionStorage.setItem(TOKEN_KEY, m[1]); history.replaceState(null, '', location.pathname); }
  const wanted = location.hash.slice(1);
  if (PANELS.has(wanted) && wanted !== 'setup') currentPanel = wanted;
  updateConn();
  $('logfilter').addEventListener('input', filterLogs);
  $('logcopy').addEventListener('click', (ev) => copyText(visibleLogText(), ev.target));
  if (sessionStorage.getItem(TOKEN_KEY)) bootstrap(); else setStatus('Paste the API token that reels-sync studio printed.');
}

init();
