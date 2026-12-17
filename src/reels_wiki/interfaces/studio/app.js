// reels-wiki Studio (S0). Builds every element with textContent: no data is ever parsed as HTML.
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
}

async function api(path) {
  const token = sessionStorage.getItem(TOKEN_KEY) || '';
  const headers = token ? { Authorization: 'Bearer ' + token } : {};
  const res = await fetch(path, { headers, cache: 'no-store' });
  if (res.status === 401) throw new Error('Unauthorized: paste the token that reels-sync serve printed.');
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || ('HTTP ' + res.status));
  return body;
}

const pill = (ok) => el('span', { class: 'pill ' + (ok === null || ok === undefined ? 'na' : ok ? 'ok' : 'bad') },
  ok === null || ok === undefined ? 'n/a' : ok ? 'OK' : 'FAIL');
const fmtBytes = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : n + ' B';
const show = (v) => v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);

function card(title, ok, rows) {
  return el('div', { class: 'card' },
    el('h4', {}, title, pill(ok)),
    el('dl', {}, Object.entries(rows).filter(([, v]) => show(v) !== '')
      .flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, show(v))])));
}

function table(headers, rows) {
  return el('table', {},
    el('thead', {}, el('tr', {}, headers.map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.map((r) => el('tr', {}, r.map((c) => c instanceof Node ? el('td', {}, c) : el('td', { class: typeof c === 'number' ? 'num' : '' }, show(c)))))));
}

function renderHealth(h) {
  $('hints').replaceChildren(...(h.hints || []).map((t) => el('div', { class: 'hint' }, t)));
  const d = h.doctor;
  const cards = [
    card('Python', d.python.ok, { version: d.python.version }),
    card('ffmpeg', d.ffmpeg.ok, { path: d.ffmpeg.path || 'not found' }),
    card('Cookies', d.cookies.ok, { browser: d.cookies.cookies_from_browser, file: d.cookies.cookies_file }),
    card('API keys', d.api_keys.ok, { primary: d.api_keys.primary_provider, fallback: d.api_keys.fallback_provider,
      groq: d.api_keys.groq_configured ? 'set' : 'not set', gemini: d.api_keys.gemini_configured ? 'set' : 'not set' }),
    card('Vault', d.vault.ok, { path: d.vault.path, writable: d.vault.writable }),
    card('Queue database', h.queue.ok, { exists: h.queue.exists, schema: show(h.queue.schema_versions) + ' / ' + h.queue.latest_schema,
      integrity: h.queue.integrity, jobs: h.queue.jobs_by_status, note: h.queue.note || h.queue.error }),
    card('Library database', h.library.ok, { enabled: h.library.enabled, exists: h.library.exists,
      schema: show(h.library.schema_versions) + ' / ' + h.library.latest_schema, integrity: h.library.integrity,
      'FK problems': h.library.foreign_key_problems, counts: h.library.counts, note: h.library.note || h.library.error }),
  ];
  if (h.reconcile) {
    cards.push(card('Reconcile', h.reconcile.ok, { open: h.reconcile.open, skipped: h.reconcile.skipped,
      issues: (h.reconcile.issues || []).slice(0, 10).map((i) => i.kind + ':' + (i.shortcode || i.path || '')).join(', ') }));
  }
  $('health').replaceChildren(...cards);
  $('mode').textContent = h.settings.has_vault ? 'vault + library' : 'library only';
}

function renderProviders(p) {
  const rows = p.synthesis.map((s) => [s.name, s.role || '', s.model || '', s.key_set === null ? 'not needed' : s.key_set ? 'set' : 'not set', pill(s.ready)]);
  rows.push(['transcription: ' + p.transcription.provider, p.transcription.enabled ? 'enabled' : 'off', p.transcription.model, '', pill(p.transcription.ready)]);
  rows.push(['vision: ' + p.vision.provider, p.vision.enabled ? 'enabled' : 'off', p.vision.model + ' x' + p.vision.frames, '', pill(p.vision.ready)]);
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
    db('Vault embeddings', s.vault_embeddings_db),
  ]));
}

function renderConfig(c) {
  $('secrets').replaceChildren(table(['Secret', 'Set'], Object.entries(c.secrets).map(([k, v]) => [k, v.set ? 'set' : 'not set'])));
  $('config').textContent = JSON.stringify(c.config, null, 2);
}

let logSince = 0;
async function loadLogs(reset = false) {
  if (reset) { logSince = 0; $('logs').textContent = ''; }
  const data = await api('/v1/system/logs?level=' + encodeURIComponent($('loglevel').value) + '&since=' + logSince);
  $('logmeta').textContent = 'Logger level: ' + data.effective_level;
  for (const r of data.records) {
    $('logs').append(document.createTextNode(r.time + ' ' + r.level.padEnd(7) + ' ' + r.logger + ': ' + r.message + '\n'));
    logSince = Math.max(logSince, r.seq);
  }
}

async function loadDiagnostics() {
  setStatus('Loading...');
  try {
    const deep = $('deep').checked ? '?deep=1' : '';
    const [health, providers, storage, config] = await Promise.all([
      api('/v1/system/health' + deep), api('/v1/system/providers'), api('/v1/system/storage'), api('/v1/system/config'),
    ]);
    renderHealth(health); renderProviders(providers); renderStorage(storage); renderConfig(config);
    await loadLogs(true);
    setStatus('Updated ' + new Date().toLocaleTimeString());
  } catch (err) {
    setStatus(err.message, true);
  }
}

function init() {
  $('auth').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const t = $('token').value.trim();
    if (t) sessionStorage.setItem(TOKEN_KEY, t);
    $('token').value = '';
    loadDiagnostics();
  });
  $('forget').addEventListener('click', () => { sessionStorage.removeItem(TOKEN_KEY); setStatus('Token forgotten.'); });
  $('refresh').addEventListener('click', loadDiagnostics);
  $('deep').addEventListener('change', loadDiagnostics);
  $('loglevel').addEventListener('change', () => loadLogs(true).catch((e) => setStatus(e.message, true)));
  if (sessionStorage.getItem(TOKEN_KEY)) loadDiagnostics(); else setStatus('Paste the API token that reels-sync serve printed.');
}

init();
