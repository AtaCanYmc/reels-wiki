// reels-wiki Studio: AI Provider Manager (bring your own key). Every element is built with textContent.
// The server never sends a key value; this page only ever sends keys the user typed, and clears them after use.
let h = null; // helpers from app.js: el, $, api, setStatus, showError, errorBox, table, loading, pill, card, waitForRestart

const st = { data: null, work: null, sha: null, editing: null, bound: false };
const TASK_HELP = {
  synthesis: 'writes the atomic note (synthesis.contract: atomic)',
  extraction: 'extracts evidence-cited knowledge items; follows synthesis when unset',
  vision: 'reads video frames and carousel images (needs a vision model)',
  transcription: 'speech to text via /audio/transcriptions',
  embeddings: 'text embeddings via /embeddings',
  classification: 'short label decisions (JSON chat)',
  reranking: 'orders search candidates via /rerank or embedding similarity',
};
const clone = (v) => JSON.parse(JSON.stringify(v || {}));
const canSave = () => !!(st.data && st.data.can_save);

function out(id, text, ok) {
  const n = h.$(id);
  n.className = ok === true ? 'ok' : ok === false ? 'bad' : 'muted';
  n.textContent = text;
}

// ------------------------------------------------------------------ overview
function renderProviders() {
  const d = st.data;
  const rows = d.providers.map((p) => {
    const test = h.el('button', { type: 'button' }, 'Test');
    test.addEventListener('click', () => { editProvider(p.name); runTest(false); });
    const edit = h.el('button', { type: 'button' }, 'Edit');
    edit.addEventListener('click', () => editProvider(p.name));
    return [h.el('strong', { class: 'mono' }, p.name), p.label || '', p.base_url || '', p.api_key_env || (p.auth === 'none' ? 'no key' : ''),
      p.auth === 'none' ? 'not needed' : h.el('span', { class: 'pill ' + (p.key_set ? 'ok' : 'na') }, p.key_set ? 'set' : 'not set'), p.local ? 'local' : 'cloud', (p.used_by || []).join(', '),
      p.error ? h.el('span', { class: 'bad' }, p.error) : h.pill(p.ready), h.el('span', {}, test, ' ', edit)];
  });
  h.$('ai-providers').replaceChildren(rows.length
    ? h.table(['Name', 'Provider', 'Base URL', 'Key variable', 'Key', 'Where', 'Used by', 'Ready', ''], rows)
    : h.el('p', { class: 'muted' }, 'No provider is configured in ai.providers. Built-in presets work without an entry: use one in a task as preset:model, for example openrouter:qwen/qwen3-235b-a22b.'));
}

function renderRouting() {
  const r = st.data.routing;
  const rows = st.data.tasks.map((t) => {
    const x = r[t];
    if (!x.routed) return [t, h.el('span', { class: 'muted' }, 'legacy: ' + x.legacy), '', TASK_HELP[t]];
    const chain = h.el('span', {}, x.chain.map((e, i) => h.el('span', { class: 'chip ' + (e.ready ? 'ok' : 'bad'),
      title: e.error || ((e.key_env ? e.key_env + (e.key_set ? ' set' : ' not set') : 'no key needed') + (e.capabilities ? ' · context ' + (e.capabilities.context_window || 'unknown') : '')) },
    (i ? 'then ' : '') + e.ref)));
    return [t, chain, x.on_overflow, TASK_HELP[t]];
  });
  h.$('ai-routing').replaceChildren(h.table(['Task', 'Models (in order)', 'Prompt too long', 'Used for'], rows));
}

function renderCredentials() {
  const creds = st.data.credentials || [];
  h.$('ai-creds').replaceChildren(h.table(['Variable', 'Status', 'Used by', 'Set or replace', ''], creds.map((c) => {
    const input = h.el('input', { type: 'password', autocomplete: 'new-password', spellcheck: 'false', placeholder: c.set ? 'stored (leave blank to keep)' : 'paste key', 'aria-label': c.env });
    const save = h.el('button', { type: 'button', 'data-ai-write': '' }, 'Save');
    save.addEventListener('click', () => saveKey(c.env, input));
    const del = h.el('button', { type: 'button', 'data-ai-write': '', 'data-needs-file': c.in_file ? '1' : '0',
      title: c.in_file ? 'Delete it from .env' : 'Not in .env (set in the environment, or not set)' }, 'Remove');
    del.addEventListener('click', () => removeKey(c.env));
    return [h.el('span', { class: 'mono' }, c.env), c.set ? h.el('span', { class: 'pill ok' }, c.in_file ? 'set (.env)' : 'set (environment)') : h.el('span', { class: 'pill na' }, 'not set'),
      (c.used_by || []).join(', '), input, h.el('span', {}, save, ' ', del)];
  })));
  applyWrite();
}

function applyWrite() {
  for (const b of document.querySelectorAll('[data-ai-write]')) b.disabled = !canSave() || b.dataset.needsFile === '0';
  h.$('ai-readonly').hidden = canSave();
}

// ------------------------------------------------------------------ provider editor
function presetOptions() {
  const sel = h.$('ai-p-preset');
  if (sel.options.length > 1) return;
  for (const p of st.data.presets) sel.append(h.el('option', { value: p.name }, p.label + ' (' + p.name + ')'));
}

function editProvider(name) {
  const p = (st.work.providers || {})[name] || {};
  st.editing = name;
  h.$('ai-p-name').value = name || '';
  h.$('ai-p-preset').value = p.preset || ((st.data.presets.some((x) => x.name === name)) ? name : '');
  h.$('ai-p-kind').value = p.kind || 'openai_compatible';
  h.$('ai-p-url').value = p.base_url || '';
  h.$('ai-p-env').value = p.api_key_env || '';
  h.$('ai-p-auth').value = p.auth || '';
  h.$('ai-p-authheader').value = p.auth_header || '';
  h.$('ai-p-headers').value = p.headers ? JSON.stringify(p.headers) : '';
  h.$('ai-p-params').value = p.params ? JSON.stringify(p.params) : '';
  h.$('ai-p-timeout').value = p.timeout_seconds || '';
  h.$('ai-p-model').value = p.default_model || '';
  h.$('ai-p-key').value = '';
  out('ai-p-out', name ? 'Editing ' + name + '.' : 'New provider.');
  h.$('ai-p-test-out').replaceChildren();
  h.$('ai-editor').open = true;
  presetHint();
}

function presetHint() {
  const p = st.data.presets.find((x) => x.name === (h.$('ai-p-preset').value || h.$('ai-p-name').value.trim()));
  h.$('ai-p-hint').textContent = p ? 'Preset ' + p.label + ': ' + p.base_url + (p.api_key_env ? ', key in ' + p.api_key_env : ', no key needed')
    + '. Fields left blank use these values.' : 'No preset: set the base URL (ending before /chat/completions) and, for a cloud API, a key variable.';
}

function parseJsonField(id, label) {
  const raw = h.$(id).value.trim();
  if (!raw) return undefined;
  try {
    const v = JSON.parse(raw);
    if (v && typeof v === 'object' && !Array.isArray(v)) return v;
  } catch { /* reported below */ }
  throw new Error(label + ' must be a JSON object, for example {"top_p": 0.9}');
}

function providerFromForm() {
  const p = {};
  const set = (k, v) => { if (v !== undefined && v !== null && v !== '') p[k] = v; };
  const name = h.$('ai-p-name').value.trim();
  const preset = h.$('ai-p-preset').value;
  if (preset && preset !== name) p.preset = preset;
  if (h.$('ai-p-kind').value !== 'openai_compatible') p.kind = h.$('ai-p-kind').value;
  set('base_url', h.$('ai-p-url').value.trim());
  set('api_key_env', h.$('ai-p-env').value.trim());
  set('auth', h.$('ai-p-auth').value);
  set('auth_header', h.$('ai-p-authheader').value.trim());
  set('headers', parseJsonField('ai-p-headers', 'Headers'));
  set('params', parseJsonField('ai-p-params', 'Body parameters'));
  const t = Number(h.$('ai-p-timeout').value);
  if (t > 0) p.timeout_seconds = t;
  set('default_model', h.$('ai-p-model').value.trim());
  return { name, provider: p };
}

function applyProvider() {
  let f;
  try { f = providerFromForm(); } catch (err) { out('ai-p-out', err.message, false); return; }
  if (!/^[a-z][a-z0-9_-]{0,39}$/.test(f.name)) { out('ai-p-out', 'Name: lowercase letters, digits, - and _, starting with a letter.', false); return; }
  st.work.providers = st.work.providers || {};
  if (st.editing && st.editing !== f.name) delete st.work.providers[st.editing];
  st.work.providers[f.name] = f.provider;
  st.editing = f.name;
  out('ai-p-out', 'Added to the unsaved changes. Review and save below.', true);
  renderPending();
}

function removeProvider() {
  const name = h.$('ai-p-name').value.trim();
  if (!st.work.providers || !st.work.providers[name]) { out('ai-p-out', name + ' is not in ai.providers.', false); return; }
  delete st.work.providers[name];
  out('ai-p-out', name + ' removed from the unsaved changes. Tasks that still use it will fail validation.', true);
  renderPending();
}

async function runTest(deep) {
  let f;
  try { f = providerFromForm(); } catch (err) { out('ai-p-out', err.message, false); return; }
  const box = h.$('ai-p-test-out');
  if (st.data.mock) { box.replaceChildren(h.el('p', { class: 'muted' }, 'Connection tests are off in mock mode (no network calls).')); return; }
  box.replaceChildren(h.el('span', { class: 'spin' }), deep ? ' testing (sends one tiny chat request)...' : ' testing...');
  const key = h.$('ai-p-key').value.trim();
  try {
    const r = await h.api('/v1/ai/test', { name: f.name, provider: f.provider, api_key: key || undefined, model: h.$('ai-p-model').value.trim() || undefined, deep });
    const rows = r.steps.map((s) => [s.step, h.pill(s.ok), s.latency_ms === undefined ? '' : s.latency_ms + ' ms',
      s.usage ? s.usage.prompt_tokens + ' in / ' + s.usage.completion_tokens + ' out' : '', s.detail]);
    const parts = [h.el('p', { class: r.ok ? 'ok' : 'bad' }, r.ok ? 'Connected.' : 'Not working: ' + r.detail), h.table(['Step', 'Result', 'Latency', 'Tokens', 'Detail'], rows)];
    if (r.capabilities) {
      const c = r.capabilities;
      parts.push(h.card('Model ' + r.model, 'info', { listed: r.model_listed === null ? 'unknown' : r.model_listed ? 'yes' : 'not in /models',
        chat: c.chat, 'JSON mode': c.json_mode, vision: c.vision, embeddings: c.embeddings, transcription: c.transcription, rerank: c.rerank,
        'context window': c.context_window || 'unknown', 'max output': c.max_output_tokens || 'unknown',
        detected: Object.entries(c.sources).map(([k, v]) => k + ':' + v).join(' ') }));
    }
    if (r.models && r.models.length) parts.push(h.el('details', {}, h.el('summary', {}, r.models.length + ' models'), h.el('pre', {}, r.models.join('\n'))));
    box.replaceChildren(...parts);
  } catch (err) { box.replaceChildren(h.errorBox(err)); }
}

// ------------------------------------------------------------------ tasks editor
function renderTaskEditor() {
  const tasks = (st.work.tasks = st.work.tasks || {});
  const rows = st.data.tasks.map((t) => {
    const cur = tasks[t] || {};
    const model = h.el('input', { type: 'text', spellcheck: 'false', placeholder: 'provider:model (blank = legacy setting)', 'aria-label': t + ' model' });
    model.value = cur.model || '';
    const fallbacks = h.el('input', { type: 'text', spellcheck: 'false', placeholder: 'comma separated', 'aria-label': t + ' fallbacks' });
    fallbacks.value = (cur.fallbacks || []).join(', ');
    const overflow = h.el('select', { 'aria-label': t + ' on overflow' }, ['fallback', 'truncate', 'error'].map((v) => h.el('option', { value: v }, v)));
    overflow.value = cur.on_overflow || 'fallback';
    const maxOut = h.el('input', { type: 'number', min: '1', placeholder: 'auto', 'aria-label': t + ' max output tokens' });
    maxOut.value = cur.max_output_tokens || '';
    const sync = () => {
      const m = model.value.trim();
      if (!m) { delete tasks[t]; renderPending(); return; }
      const next = { ...cur, model: m, fallbacks: fallbacks.value.split(',').map((x) => x.trim()).filter(Boolean) };
      if (overflow.value !== 'fallback') next.on_overflow = overflow.value; else delete next.on_overflow;
      if (Number(maxOut.value) > 0) next.max_output_tokens = Number(maxOut.value); else delete next.max_output_tokens;
      if (!next.fallbacks.length) delete next.fallbacks;
      tasks[t] = next; renderPending();
    };
    for (const n of [model, fallbacks, overflow, maxOut]) n.addEventListener('change', sync);
    return [h.el('strong', {}, t), model, fallbacks, overflow, maxOut];
  });
  h.$('ai-tasks').replaceChildren(h.table(['Task', 'Model', 'Fallbacks', 'Prompt too long', 'Max output tokens'], rows));
}

// ------------------------------------------------------------------ pending changes
const normalized = (ai) => JSON.stringify(ai || {}, Object.keys(ai || {}).sort());
function cleanWork() {
  const w = clone(st.work);
  if (w.providers && !Object.keys(w.providers).length) delete w.providers;
  if (w.tasks && !Object.keys(w.tasks).length) delete w.tasks;
  return w;
}

function renderPending() {
  const dirty = JSON.stringify(cleanWork()) !== JSON.stringify(st.data.ai || {});
  h.$('ai-dirty').textContent = dirty ? 'Unsaved changes.' : 'No unsaved changes.';
  h.$('ai-dirty').className = dirty ? 'hint' : 'muted';
  h.$('ai-preview').disabled = !dirty || !canSave();
  h.$('ai-discard').disabled = !dirty;
  h.$('ai-save').disabled = true;
  h.$('ai-diff').replaceChildren();
}

function lineDiff(a, b) {
  const A = a.split('\n'); const B = b.split('\n');
  const setA = new Set(A); const setB = new Set(B);
  return [...A.filter((l) => !setB.has(l)).map((l) => h.el('span', { class: 'del' }, '- ' + l + '\n')),
    ...B.filter((l) => !setA.has(l)).map((l) => h.el('span', { class: 'add' }, '+ ' + l + '\n'))];
}

async function preview() {
  try {
    const r = await h.api('/v1/ai/config', { ai: cleanWork(), expected_sha256: st.sha, dry_run: true });
    const before = JSON.stringify(st.data.ai || {}, null, 2); const after = JSON.stringify(cleanWork(), null, 2);
    h.$('ai-diff').replaceChildren(h.el('h4', {}, 'ai: section, before and after'), h.el('pre', { class: 'diff' }, ...lineDiff(before, after)),
      h.el('details', {}, h.el('summary', {}, 'Whole config.yaml after saving (comments are not kept; a backup is)'), h.el('pre', {}, r.config_preview)));
    h.$('ai-save').disabled = false;
  } catch (err) { h.$('ai-diff').replaceChildren(errorList(err)); }
}

function errorList(err) {
  const b = err.body || {};
  if (b.errors) return h.el('div', { class: 'errbox' }, h.el('strong', {}, 'Not saved: fix these first.'), h.el('ul', {}, b.errors.map((e) => h.el('li', {}, e.field + ': ' + e.message))));
  return h.errorBox(err);
}

async function afterWrite(r, what) {
  if (r.reloading) {
    h.setStatus(what + ' Reloading the server with the new configuration...');
    await h.waitForRestart(false);
    return load();
  }
  if (r.restart_required) h.setStatus(what + ' Restart reels-sync studio (or serve) to use it: this server was not started with reload support.');
  else h.setStatus(what);
  return load();
}

async function save() {
  h.$('ai-save').disabled = true;
  try {
    const r = await h.api('/v1/ai/config', { ai: cleanWork(), expected_sha256: st.sha });
    await afterWrite(r, r.written ? 'Saved config.yaml (backup: ' + r.backup + ').' : 'Nothing changed.');
  } catch (err) {
    if (err.status === 409) h.$('ai-diff').replaceChildren(h.el('p', { class: 'bad' }, 'config.yaml changed on disk since this page read it. Discard to reload it, then apply your edits again.'));
    else h.$('ai-diff').replaceChildren(errorList(err));
  }
}

async function saveKey(env, input) {
  const value = input.value.trim();
  if (!value) { h.setStatus('Paste a key first.', true); return; }
  try {
    const r = await h.api('/v1/ai/credentials', { env, value });
    input.value = '';
    await afterWrite(r, env + (r.written ? ' saved to .env.' : ' unchanged.'));
  } catch (err) { input.value = ''; h.showError(err); }
}

async function removeKey(env) {
  try { await afterWrite(await h.api('/v1/ai/credentials/remove', { env }), env + ' removed from .env.'); }
  catch (err) { h.showError(err); }
}

// ------------------------------------------------------------------ model calls (processing log)
async function loadCalls() {
  try {
    const data = await h.api('/v1/system/logs?level=INFO&limit=1000');
    const rx = /(\w+)=([^\s:]+)/g;
    const rows = data.records.filter((r) => r.logger === 'reels_wiki.ai').slice(-50).reverse().map((r) => {
      const f = {}; let m;
      while ((m = rx.exec(r.message)) !== null) f[m[1]] = m[2];
      const ok = /^ai call ok|done /.test(r.message);
      const detail = r.message.includes(': ') ? r.message.slice(r.message.indexOf(': ') + 2) : '';
      return [r.time, f.task || r.message.split(' ')[0], f.provider || '', f.model || '', h.pill(ok), f.latency_ms ? f.latency_ms + ' ms' : '',
        f.tokens_in ? f.tokens_in + ' / ' + (f.tokens_out || 0) : '', ok ? '' : (f.error || '') + ' ' + detail];
    });
    h.$('ai-calls').replaceChildren(rows.length ? h.table(['Time', 'Task', 'Provider', 'Model', 'OK', 'Latency', 'Tokens in / out', 'Error'], rows)
      : h.el('p', { class: 'muted' }, 'No model calls logged since the server started. Run Processing Lab, then refresh.'));
  } catch (err) { h.$('ai-calls').replaceChildren(h.errorBox(err)); }
}

// ------------------------------------------------------------------ load and bind
export async function loadAiPanel() {
  return load();
}

async function load() {
  h.loading(h.$('ai-providers'));
  try {
    st.data = await h.api('/v1/ai/overview');
    st.sha = st.data.config_sha256;
    st.work = clone(st.data.ai);
    presetOptions();
    renderProviders(); renderRouting(); renderCredentials(); renderTaskEditor(); renderPending();
    h.$('ai-mock').hidden = !st.data.mock;
    h.$('ai-litellm').textContent = st.data.litellm_installed ? 'LiteLLM is installed: kind litellm is available.' : 'kind litellm needs pip install litellm (optional).';
    applyWrite();
    loadCalls();
  } catch (err) { h.$('ai-providers').replaceChildren(h.errorBox(err)); }
}

export function initAiPanel(helpers) {
  h = helpers;
  if (st.bound) return;
  st.bound = true;
  h.$('ai-refresh').addEventListener('click', load);
  h.$('ai-new').addEventListener('click', () => editProvider(''));
  h.$('ai-p-preset').addEventListener('change', presetHint);
  h.$('ai-p-name').addEventListener('input', presetHint);
  h.$('ai-p-apply').addEventListener('click', applyProvider);
  h.$('ai-p-remove').addEventListener('click', removeProvider);
  h.$('ai-p-test').addEventListener('click', () => runTest(false));
  h.$('ai-p-test-deep').addEventListener('click', () => runTest(true));
  h.$('ai-preview').addEventListener('click', preview);
  h.$('ai-save').addEventListener('click', save);
  h.$('ai-discard').addEventListener('click', () => { st.work = clone(st.data.ai); renderTaskEditor(); renderPending(); out('ai-p-out', 'Changes discarded.'); });
  h.$('ai-calls-refresh').addEventListener('click', loadCalls);
  window.addEventListener('beforeunload', (ev) => {
    if (st.data && JSON.stringify(cleanWork()) !== JSON.stringify(st.data.ai || {})) { ev.preventDefault(); ev.returnValue = ''; }
  });
}
