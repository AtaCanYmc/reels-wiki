// reels-wiki Studio: Configuration & Environment Manager. Every element is built with textContent (no innerHTML).
// The server masks every credential before it reaches this page; this page never sees a key it did not type.
let h = null; // helpers from app.js: el, $, api, setStatus, showError, errorBox, copyable, table, waitForRestart, showPanel, hasPanel

const cfg = {
  info: null, tab: 'settings', fields: [], fieldsBy: new Map(), edits: new Map(), unset: new Set(),
  raw: { config: null, env: null }, // {loaded, text, sha256, data}
  historyFile: 'config', bound: false, previewTimer: null,
};
const MASK = '********';
const TABS = [['settings', 'Settings'], ['config', 'config.yaml'], ['env', '.env'], ['keys', 'API keys'], ['environment', 'Environment'], ['history', 'History']];
const GROUPS = {
  general: 'Storage and general', ai: 'AI providers and models', synthesis: 'AI providers and models', extraction: 'Extraction',
  queue: 'Queue', artifacts: 'Artifacts', library: 'Knowledge Library', http: 'HTTP server and Studio', mcp: 'MCP server', mock: 'Mock mode',
};
const KEY_TESTS = { GROQ_API_KEY: 'groq', GEMINI_API_KEY: 'gemini' };

// ------------------------------------------------------------------ helpers
const short = (sha) => sha ? sha.slice(0, 10) : 'none';
const fmt = (v) => v === null || v === undefined ? '(unset)' : Array.isArray(v) ? v.join(', ') : typeof v === 'object' ? JSON.stringify(v) : String(v);
const canSave = () => !!(cfg.info && cfg.info.can_save && !cfg.info.mock);

function dirty(file) {
  if (file === 'settings') return cfg.edits.size + cfg.unset.size > 0;
  const r = cfg.raw[file];
  return !!(r && r.loaded && r.text !== r.loaded.text);
}
const anyDirty = () => dirty('settings') || dirty('config') || dirty('env');

function renderTabs() {
  const box = h.$('cfg-tabs');
  box.replaceChildren(...TABS.map(([id, label]) => {
    const b = h.el('button', { type: 'button', role: 'tab', 'aria-selected': String(cfg.tab === id) },
      label, dirty(id) ? h.el('span', { class: 'cfg-dot', title: 'unsaved changes' }, ' ●') : null);
    if (cfg.tab === id) b.classList.add('active');
    b.addEventListener('click', () => { cfg.tab = id; renderTabs(); showTab(); });
    return b;
  }));
  const n = ['settings', 'config', 'env'].filter(dirty).length;
  h.$('cfg-dirty').textContent = n ? 'Unsaved changes in ' + ['settings', 'config', 'env'].filter(dirty).map((f) => ({ settings: 'Settings', config: 'config.yaml', env: '.env' })[f]).join(', ') : '';
}

function showTab() {
  for (const sec of document.querySelectorAll('#panel-config .cfg-tab')) sec.hidden = sec.dataset.tab !== cfg.tab;
  ({ settings: loadSettings, config: () => loadRaw('config'), env: () => loadRaw('env'), keys: loadKeys,
    environment: loadEnvironment, history: loadHistory })[cfg.tab]();
}

function msg(node, kind, title, rows = []) {
  node.replaceChildren(h.el('div', { class: 'result ' + kind, role: kind === 'invalid' ? 'alert' : 'status' }, h.el('strong', {}, title),
    rows.length ? h.el('ul', {}, rows.map((r) => h.el('li', {}, r))) : null));
}

function validationList(v, onLine) {
  if (!v) return null;
  const items = [...(v.errors || []), ...(v.warnings || [])];
  if (!items.length) return h.el('p', { class: 'cfg-ok' }, '✓ Valid');
  return h.el('ul', { class: 'cfg-issues' }, items.map((e) => {
    const where = e.line && onLine ? h.el('button', { type: 'button', class: 'link' }, 'line ' + e.line) : e.line ? 'line ' + e.line : null;
    if (where instanceof Node) where.addEventListener('click', () => onLine(e.line));
    return h.el('li', { class: e.severity === 'error' ? 'cfg-err' : e.severity === 'warning' ? 'cfg-warn' : '' },
      h.el('strong', {}, e.severity === 'error' ? 'Error' : 'Warning'), ' ', e.path ? h.el('span', { class: 'mono' }, e.path) : null,
      where ? [' (', where, ')'] : null, ': ', e.message, e.fix ? h.el('span', { class: 'fix' }, ' Fix: ' + e.fix) : null);
  }));
}

// A unified diff, one line per row, coloured by its first character.
function diffView(text) {
  if (!text) return h.el('p', { class: 'muted' }, 'No changes.');
  return h.el('pre', { class: 'cfg-diff' }, text.split('\n').map((line) => h.el('span', {
    class: line.startsWith('+++') || line.startsWith('---') ? 'd-file' : line.startsWith('+') ? 'd-add' : line.startsWith('-') ? 'd-del' : line.startsWith('@@') ? 'd-hunk' : '',
  }, line + '\n')));
}

function applyNotes(a) {
  if (!a) return [];
  const out = [];
  if (a.reload_applies) out.push('Takes effect after "Reload Studio" (the server restarts in place, same token).');
  if (a.restart_required) out.push('Restart required: stop the server and start it again' + (a.restart_keys && a.restart_keys.length ? ' (' + a.restart_keys.join(', ') + ' is read only at start-up)' : '') + '.');
  if (a.shadowed_by_environment && a.shadowed_by_environment.length) out.push(a.shadowed_by_environment.join(', ') + ' is also set in the environment that started this server, which wins over .env. Unset it there.');
  if (a.other_processes) out.push(a.other_processes.charAt(0).toUpperCase() + a.other_processes.slice(1) + '.');
  return out;
}

// Preview, then confirm, then save. ``body`` is the save request without confirm.
async function reviewAndSave(slot, body, label, after) {
  h.loading(slot, 'Checking...');
  let p;
  try { p = await h.api('/v1/config/preview', body); } catch (err) { slot.replaceChildren(h.errorBox(err)); return; }
  const v = p.validation;
  const parts = [h.el('h4', {}, 'Review changes to ' + label)];
  if (!p.changed) { msg(slot, 'duplicate', 'Nothing to save: the file already says this.'); return; }
  if (p.changes && p.changes.length) {
    parts.push(h.table(['Setting', 'Change', 'Before', 'After'], p.changes.map((c) => [h.el('span', { class: 'mono' }, c.key), c.change,
      c.secret ? (c.change === 'added' ? '' : MASK) : fmt(c.old), c.secret ? (c.change === 'removed' ? '' : MASK) : fmt(c.new)])));
  }
  parts.push(h.el('details', { open: '' }, h.el('summary', {}, 'Before / after diff'), diffView(p.diff)));
  if (p.comments_kept === false) parts.push(h.el('p', { class: 'hint' }, 'This file\'s layout could not be edited line by line, so it will be rewritten cleanly: comments are dropped. The diff shows the result.'));
  parts.push(validationList(v));
  const notes = applyNotes(p.apply);
  if (notes.length) parts.push(h.el('ul', { class: 'muted' }, notes.map((n) => h.el('li', {}, n))));
  const confirm = h.el('input', { type: 'checkbox' });
  const save = h.el('button', { type: 'button', class: 'primary' }, 'Save ' + label);
  const cancel = h.el('button', { type: 'button' }, 'Keep editing');
  save.disabled = true;
  const result = h.el('div', {});
  if (!v.ok) parts.push(h.el('p', { class: 'cfg-err' }, 'Fix the errors above first; nothing invalid is written.'));
  else if (!canSave()) parts.push(h.el('p', { class: 'hint' }, cfg.info.mock ? 'This Studio runs a mock sandbox and cannot change the real configuration.' : 'Saving is off. Set http.write_api: true, or start reels-sync studio --setup.'));
  else {
    parts.push(h.el('label', { class: 'inline' }, confirm, p.exists ? 'I reviewed the diff. Replace ' + label + ' (a backup is kept first).' : 'Create ' + label + '.'));
    parts.push(h.el('div', { class: 'row' }, save, cancel));
  }
  parts.push(result);
  slot.replaceChildren(h.el('div', { class: 'box cfg-review' }, parts));
  confirm.addEventListener('change', () => { save.disabled = !confirm.checked; });
  cancel.addEventListener('click', () => slot.replaceChildren());
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const res = await h.api('/v1/config/save', { ...body, expected_sha256: p.current_sha256, confirm: true });
      const rows = [res.written ? 'Saved (sha256 ' + short(res.sha256) + ').' : 'Nothing changed.'];
      if (res.backup) rows.push('Previous version kept in History (' + res.backup.id + ').');
      rows.push(...applyNotes(res.apply));
      msg(result, 'enqueued', 'Saved ' + label, rows);
      if (res.apply && res.apply.reload_applies) result.append(reloadButton());
      await after(res);
    } catch (err) {
      save.disabled = false;
      const b = err.body || {};
      result.replaceChildren(h.errorBox(err), b.validation ? validationList(b.validation) : null);
      if (b.reason === 'changed') result.append(h.el('p', { class: 'hint' }, 'Someone or something changed the file. Your edit is kept here; reload the file to merge it by hand.'));
    }
  });
}

function reloadButton() {
  const b = h.el('button', { type: 'button', class: 'primary' }, 'Reload Studio now');
  b.addEventListener('click', reloadStudio);
  return h.el('div', { class: 'row' }, b);
}

async function reloadStudio() {
  if (anyDirty()) { h.setStatus('Save or discard your unsaved changes before reloading.', true); return; }
  try {
    const r = await h.api('/v1/config/reload', {});
    if (r.reloading) {
      h.setStatus('Reloading the Studio on the saved configuration...');
      const up = await h.waitForRestart(false) || await h.waitForRestart(true);
      if (up) location.reload(); else h.setStatus('The Studio did not come back. Check the terminal running reels-sync studio.', true);
    }
  } catch (err) { h.showError(err); }
}

// ------------------------------------------------------------------ overview: files, conflicts
async function loadOverview() {
  const st = await h.api('/v1/config/state');
  cfg.info = st;
  h.$('cfg-readonly').hidden = canSave();
  h.$('cfg-readonly').textContent = st.mock ? 'This Studio runs a mock sandbox: you can inspect the real configuration but not change it. Start reels-sync studio --setup to edit it.'
    : 'Read-only: saving needs http.write_api: true in config.yaml (or reels-sync studio --setup). You can still inspect, validate and diff.';
  h.$('cfg-reload').disabled = !(st.reloadable && canSave());
  h.$('cfg-reload').title = st.reloadable ? 'Restart this server in place on the saved files' : 'This server was not started by reels-sync studio; restart it by hand';
  h.$('cfg-files').replaceChildren(...st.files.map((f) => h.el('div', { class: 'card' + (f.permissions_ok === false || f.symlink ? ' card-bad' : '') },
    h.el('h4', {}, f.label),
    h.el('dl', {}, h.el('dt', {}, 'Path'), h.el('dd', {}, h.copyable(f.path)),
      h.el('dt', {}, 'State'), h.el('dd', {}, f.symlink ? 'symbolic link (read-only here)' : f.exists ? (f.size + ' bytes, modified ' + f.modified) : 'not created yet'),
      f.mode ? [h.el('dt', {}, 'Permissions'), h.el('dd', {}, f.mode + (f.permissions_ok === false ? ' (too open)' : ''))] : null),
    f.permission_hint ? h.el('p', { class: 'fix' }, 'Fix: ' + f.permission_hint) : null)));
  renderConflicts(st.conflicts);
}

function renderConflicts(c) {
  const box = h.$('cfg-conflicts');
  if (!c || !c.conflicts.length) { box.replaceChildren(h.el('p', { class: 'cfg-ok' }, '✓ config.yaml, .env, the environment and the running server agree.')); return; }
  box.replaceChildren(h.el('ul', { class: 'cfg-issues' }, c.conflicts.map((x) => h.el('li', { class: x.severity === 'error' ? 'cfg-err' : x.severity === 'warning' ? 'cfg-warn' : '' },
    h.el('strong', {}, x.kind === 'runtime_stale' ? 'Restart or reload needed' : 'Conflict'), ' ', h.el('span', { class: 'mono' }, x.key), ': ', x.message,
    x.fix ? h.el('span', { class: 'fix' }, ' Fix: ' + x.fix) : null))));
  if (c.pending && c.pending.length) {
    box.append(h.el('details', {}, h.el('summary', {}, 'Settings the running server has not applied (' + c.pending.length + ')'),
      h.table(['Setting', 'Running', 'In files'], c.pending.map((p) => [h.el('span', { class: 'mono' }, p.key), p.secret ? MASK : fmt(p.runtime), p.secret ? MASK : fmt(p.file)]))));
    if (cfg.info && cfg.info.reloadable && canSave()) box.append(reloadButton());
  }
}

// ------------------------------------------------------------------ visual settings editor
async function loadSettings() {
  const box = h.$('cfg-settings');
  if (!cfg.fields.length || !dirty('settings')) {
    h.loading(box);
    try {
      const s = await h.api('/v1/config/schema');
      cfg.fields = s.fields;
      cfg.fieldsBy = new Map(s.fields.map((f) => [f.path, f]));
      if (!s.config_parsed) { box.replaceChildren(h.el('p', { class: 'hint' }, 'config.yaml does not parse, so the visual editor is off. Fix it in the config.yaml tab.')); return; }
    } catch (err) { box.replaceChildren(h.errorBox(err)); return; }
  }
  renderSettings();
}

const groupOf = (f) => f.ai ? 'AI providers and models' : GROUPS[f.group] || f.group.replace(/_/g, ' ');

function fieldValue(f) {
  if (cfg.unset.has(f.path)) return f.default;
  if (cfg.edits.has(f.path)) return cfg.edits.get(f.path);
  return f.in_file ? f.value : f.default;
}

function input(f) {
  const v = fieldValue(f);
  let node;
  if (f.kind === 'bool') {
    node = h.el('input', { type: 'checkbox' }); node.checked = !!v;
  } else if (f.kind === 'enum') {
    node = h.el('select', {}, f.nullable ? h.el('option', { value: '' }, '(none)') : null, f.options.map((o) => h.el('option', { value: String(o) }, String(o))));
    node.value = v === null || v === undefined ? '' : String(v);
  } else {
    node = h.el('input', { type: f.kind === 'int' || f.kind === 'float' ? 'number' : 'text', spellcheck: 'false' });
    if (f.kind === 'int') node.step = '1'; else if (f.kind === 'float') node.step = 'any';
    if (f.min !== undefined) node.min = String(f.min);
    if (f.max !== undefined) node.max = String(f.max);
    node.value = v === null || v === undefined ? '' : Array.isArray(v) ? v.join(', ') : String(v);
    node.placeholder = f.default === null || f.default === undefined ? (f.nullable ? '(none)' : '') : 'default: ' + fmt(f.default);
  }
  node.id = 'cfgf-' + f.path.replace(/\./g, '-');
  node.addEventListener('change', () => {
    let val;
    if (f.kind === 'bool') val = node.checked;
    else if (node.value === '' && (f.nullable || !f.required)) val = null;
    else if (f.kind === 'int') val = parseInt(node.value, 10);
    else if (f.kind === 'float') val = parseFloat(node.value);
    else if (f.kind === 'list') val = node.value.split(',').map((x) => x.trim()).filter(Boolean);
    else val = node.value;
    cfg.unset.delete(f.path);
    if (val === null && !f.nullable) { cfg.edits.delete(f.path); if (f.in_file) cfg.unset.add(f.path); }
    else if (JSON.stringify(val) === JSON.stringify(f.in_file ? f.value : f.default) && f.in_file) cfg.edits.delete(f.path);
    else cfg.edits.set(f.path, val);
    renderTabs(); renderSettingsFooter();
  });
  return node;
}

function renderSettings() {
  const box = h.$('cfg-settings');
  const groups = new Map();
  for (const f of cfg.fields) {
    const g = groupOf(f);
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(f);
  }
  const filter = (h.$('cfg-filter').value || '').toLowerCase();
  const out = [];
  for (const [name, fields] of groups) {
    const rows = fields.filter((f) => !filter || f.path.toLowerCase().includes(filter) || (f.description || '').toLowerCase().includes(filter)).map((f) => {
      const badges = [];
      if (f.in_file) badges.push(h.el('span', { class: 'tag' }, 'in config.yaml'));
      else badges.push(h.el('span', { class: 'tag muted' }, 'default'));
      if (f.overridden) badges.push(h.el('span', { class: 'tag warn', title: 'the environment variable wins' }, 'overridden by ' + f.override_env));
      if ('runtime' in f && !f.secret && f.kind !== 'complex' && JSON.stringify(f.runtime) !== JSON.stringify(f.in_file ? f.value : f.default)) {
        badges.push(h.el('span', { class: 'tag warn', title: 'the running server uses ' + fmt(f.runtime) }, 'running: ' + fmt(f.runtime)));
      }
      if (cfg.edits.has(f.path) || cfg.unset.has(f.path)) badges.push(h.el('span', { class: 'tag edited' }, 'edited'));
      let control;
      if (f.secret) control = h.el('span', { class: 'muted' }, f.set ? MASK + ' (set in config.yaml; move it to .env under API keys)' : 'not set; use API keys');
      else if (f.kind === 'complex') control = h.el('span', { class: 'muted' }, f.has_value ? 'set: edit in the config.yaml tab' : 'not set: add it in the config.yaml tab');
      else control = input(f);
      const reset = h.el('button', { type: 'button', class: 'copy', title: 'Remove from config.yaml so the default applies' }, 'Use default');
      reset.hidden = f.secret || f.kind === 'complex' || !(f.in_file || cfg.edits.has(f.path)) || cfg.unset.has(f.path);
      reset.addEventListener('click', () => { cfg.edits.delete(f.path); if (f.in_file) cfg.unset.add(f.path); renderTabs(); renderSettings(); });
      return h.el('div', { class: 'cfg-field' },
        h.el('label', { for: 'cfgf-' + f.path.replace(/\./g, '-') }, h.el('span', { class: 'mono' }, f.path), ...badges),
        h.el('div', { class: 'cfg-control' }, control, reset),
        f.description ? h.el('p', { class: 'muted small' }, f.description + (f.min !== undefined || f.max !== undefined ? ' Range ' + (f.min ?? '') + ' to ' + (f.max ?? '') + '.' : '')) : null);
    });
    if (!rows.length) continue;
    const sec = h.el('details', { class: 'cfg-group', open: '' }, h.el('summary', {}, name + ' (' + rows.length + ')'), ...rows);
    if (name === 'AI providers and models') {
      const tools = h.el('div', { class: 'row' });
      if (h.hasPanel('ai')) {
        const b = h.el('button', { type: 'button' }, 'Open AI providers');
        b.addEventListener('click', () => h.showPanel('ai'));
        tools.append(b);
      }
      const keys = h.el('button', { type: 'button' }, 'Manage API keys');
      keys.addEventListener('click', () => { cfg.tab = 'keys'; renderTabs(); showTab(); });
      tools.append(keys, h.el('span', { class: 'muted small' }, 'Provider credentials live in .env, never in config.yaml.'));
      sec.append(tools);
    }
    out.push(sec);
  }
  box.replaceChildren(...out);
  renderSettingsFooter();
}

function renderSettingsFooter() {
  const n = cfg.edits.size + cfg.unset.size;
  h.$('cfg-settings-note').textContent = n ? n + ' unsaved change' + (n === 1 ? '' : 's') : 'No changes';
  h.$('cfg-settings-review').disabled = !n;
  h.$('cfg-settings-discard').disabled = !n;
}

function reviewSettings() {
  reviewAndSave(h.$('cfg-settings-preview'), { file: 'config', changes: { set: Object.fromEntries(cfg.edits), unset: [...cfg.unset] } }, 'config.yaml', async () => {
    cfg.edits.clear(); cfg.unset.clear(); cfg.fields = []; cfg.raw.config = null;
    renderTabs(); await loadSettings(); await loadOverview();
  });
}

// ------------------------------------------------------------------ raw editors with highlighting
function highlightLine(file, line) {
  const parts = [];
  const push = (cls, text) => { if (text) parts.push(cls ? h.el('span', { class: cls }, text) : text); };
  if (/^\s*#/.test(line)) { push('t-com', line); return parts; }
  let body = line;
  let comment = '';
  const ci = line.search(/\s#/);
  if (ci >= 0 && !/["']/.test(line.slice(0, ci))) { body = line.slice(0, ci); comment = line.slice(ci); }
  const m = file === 'env' ? body.match(/^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=)(.*)$/)
    : body.match(/^(\s*(?:-\s+)?)([A-Za-z0-9_.\-"']+)(\s*:)(.*)$/);
  if (m) {
    push('', m[1]); push('t-key', m[2]); push('t-punc', m[3]);
    const val = m[4];
    const vt = val.trim();
    push(vt === MASK ? 't-mask' : /^["']/.test(vt) ? 't-str' : /^(true|false|yes|no|null|~)$/i.test(vt) ? 't-kw' : /^-?\d+(\.\d+)?$/.test(vt) ? 't-num' : 't-val', val);
  } else if (file !== 'env' && /^\s*-\s/.test(body)) { push('t-punc', body.match(/^\s*-/)[0]); push('t-val', body.replace(/^\s*-/, '')); } else push('', body);
  push('t-com', comment);
  return parts;
}

function renderHighlight(file) {
  const r = cfg.raw[file];
  const pre = h.$('cfg-hl-' + file);
  const bad = new Set(((r.validation && r.validation.errors) || []).map((e) => e.line).filter(Boolean));
  const lines = r.text.split('\n');
  pre.replaceChildren(...lines.map((line, i) => h.el('span', { class: 'hl-line' + (bad.has(i + 1) ? ' hl-bad' : '') }, ...highlightLine(file, line), '\n')));
  h.$('cfg-gutter-' + file).textContent = lines.map((_, i) => String(i + 1)).join('\n');
}

function gotoLine(file, n) {
  const ta = h.$('cfg-ta-' + file);
  const lines = ta.value.split('\n');
  const start = lines.slice(0, n - 1).reduce((a, l) => a + l.length + 1, 0);
  ta.focus();
  ta.setSelectionRange(start, start + (lines[n - 1] || '').length);
  const lh = parseFloat(getComputedStyle(ta).lineHeight) || 18;
  ta.scrollTop = Math.max(0, (n - 4) * lh);
  syncScroll(file);
}

function syncScroll(file) {
  const ta = h.$('cfg-ta-' + file);
  h.$('cfg-hl-' + file).scrollTop = ta.scrollTop; h.$('cfg-hl-' + file).scrollLeft = ta.scrollLeft;
  h.$('cfg-gutter-' + file).scrollTop = ta.scrollTop;
}

async function loadRaw(file, force = false) {
  const status = h.$('cfg-raw-status-' + file);
  if (cfg.raw[file] && !force) { renderRaw(file); return; }
  h.loading(status);
  try {
    const d = await h.api('/v1/config/file?file=' + file);
    if (!d.raw_available) {
      cfg.raw[file] = null;
      h.$('cfg-ta-' + file).value = ''; h.$('cfg-ta-' + file).disabled = true;
      status.replaceChildren(h.el('p', { class: 'hint' }, d.raw_hint));
      return;
    }
    cfg.raw[file] = { loaded: d, text: d.text, validation: d.validation };
    h.$('cfg-ta-' + file).disabled = false;
    h.$('cfg-ta-' + file).value = d.text;
  } catch (err) { status.replaceChildren(h.errorBox(err)); return; }
  renderRaw(file);
}

function renderRaw(file) {
  const r = cfg.raw[file];
  if (!r) return;
  const d = r.loaded;
  h.$('cfg-raw-meta-' + file).textContent = (d.exists ? d.path + ' · sha256 ' + short(d.sha256) : d.path + ' (new file)') +
    (d.masked_keys && d.masked_keys.length ? ' · ' + d.masked_keys.length + ' secret' + (d.masked_keys.length === 1 ? '' : 's') + ' shown as ' + MASK : '');
  renderHighlight(file);
  const status = h.$('cfg-raw-status-' + file);
  status.replaceChildren(validationList(r.validation, (n) => gotoLine(file, n)) || '');
  h.$('cfg-raw-review-' + file).disabled = !dirty(file);
  h.$('cfg-raw-discard-' + file).disabled = !dirty(file);
}

function onRawInput(file) {
  const r = cfg.raw[file];
  if (!r) return;
  r.text = h.$('cfg-ta-' + file).value;
  renderHighlight(file); renderTabs();
  h.$('cfg-raw-review-' + file).disabled = !dirty(file);
  h.$('cfg-raw-discard-' + file).disabled = !dirty(file);
  clearTimeout(cfg.previewTimer);
  // Live validation: the server checks the text (nothing is written).
  cfg.previewTimer = setTimeout(async () => {
    try {
      const p = await h.api('/v1/config/preview', { file, text: r.text });
      r.validation = p.validation;
      renderHighlight(file);
      h.$('cfg-raw-status-' + file).replaceChildren(validationList(p.validation, (n) => gotoLine(file, n)));
    } catch (err) { h.$('cfg-raw-status-' + file).replaceChildren(h.errorBox(err)); }
  }, 600);
}

// ------------------------------------------------------------------ API keys
async function loadKeys() {
  const box = h.$('cfg-keys');
  h.loading(box);
  let env;
  try { env = await h.api('/v1/config/environment'); } catch (err) { box.replaceChildren(h.errorBox(err)); return; }
  const secrets = env.variables.filter((v) => v.secret);
  const rows = secrets.map((v) => {
    const inp = h.el('input', { type: 'password', autocomplete: 'off', spellcheck: 'false', placeholder: v.set ? 'paste a new value to replace' : 'paste the key' });
    const save = h.el('button', { type: 'button', class: 'primary' }, v.in_env_file ? 'Replace' : 'Save');
    const del = h.el('button', { type: 'button' }, 'Remove');
    const out = h.el('span', { class: 'muted small' });
    del.hidden = !v.in_env_file;
    save.disabled = del.disabled = !canSave();
    save.addEventListener('click', () => setKey(v.key, inp.value, out, inp));
    del.addEventListener('click', () => { if (del.dataset.armed) setKey(v.key, null, out, inp); else { del.dataset.armed = '1'; del.textContent = 'Confirm remove'; } });
    const test = KEY_TESTS[v.key] ? h.el('button', { type: 'button' }, 'Test') : null;
    if (test) test.addEventListener('click', () => testKey(KEY_TESTS[v.key], inp.value, out, test));
    return h.el('div', { class: 'cfg-key' },
      h.el('div', {}, h.el('strong', { class: 'mono' }, v.key), ' ', h.el('span', { class: 'pill ' + (v.set ? 'ok' : 'na') }, v.set ? 'set' : v.placeholder ? 'placeholder' : 'not set'),
        v.source ? h.el('span', { class: 'muted small' }, ' from ' + v.source) : null,
        v.differs ? h.el('span', { class: 'tag warn' }, 'environment overrides .env') : null),
      v.purpose ? h.el('p', { class: 'muted small' }, v.purpose) : null,
      h.el('div', { class: 'row' }, inp, save, del, test, out));
  });
  const name = h.el('input', { type: 'text', placeholder: 'OPENROUTER_API_KEY', spellcheck: 'false', autocomplete: 'off', class: 'mono' });
  const value = h.el('input', { type: 'password', placeholder: 'value', autocomplete: 'off', spellcheck: 'false' });
  const add = h.el('button', { type: 'button' }, 'Add key');
  const addOut = h.el('span', { class: 'muted small' });
  add.disabled = !canSave();
  add.addEventListener('click', () => setKey(name.value.trim().toUpperCase(), value.value, addOut, value));
  box.replaceChildren(
    h.el('p', { class: 'muted' }, 'Keys are written to ' + env.env_path + ' (permissions 600) and never sent back to this page. Each save keeps a backup in History.'),
    ...rows,
    h.el('h4', {}, 'Add a key for another provider'),
    h.el('p', { class: 'muted small' }, 'Name it …_API_KEY, …_TOKEN or …_SECRET so it is masked everywhere, then reference it from config.yaml (for example api_key_env: OPENROUTER_API_KEY).'),
    h.el('div', { class: 'row' }, name, value, add, addOut));
}

async function setKey(key, value, out, inp) {
  if (value !== null && !String(value).trim()) { out.textContent = 'Paste a value first.'; return; }
  out.textContent = 'Saving...';
  try {
    const sha = (await h.api('/v1/config/file?file=env')).sha256;
    const res = await h.api('/v1/config/secrets', { key, value: value === null ? null : value.trim(), expected_sha256: sha, confirm: true });
    inp.value = '';
    const notes = applyNotes(res.apply);
    out.textContent = (res.written ? (value === null ? 'Removed.' : 'Saved.') : 'Unchanged.') + (notes.length ? ' ' + notes.join(' ') : '');
    cfg.raw.env = null;
    setTimeout(() => { loadKeys(); loadOverview(); }, 1400);
  } catch (err) { out.replaceChildren(h.errorBox(err)); }
}

async function testKey(provider, key, out, btn) {
  btn.disabled = true; out.textContent = 'Testing...';
  try {
    const r = await h.api('/v1/setup/providers/test', { provider, api_key: key && key.trim() ? key.trim() : null });
    out.textContent = (r.ok ? '✓ ' : '✗ ') + r.detail + (r.models ? ' (' + r.models + ' models)' : '');
  } catch (err) { out.replaceChildren(h.errorBox(err)); }
  btn.disabled = false;
}

// ------------------------------------------------------------------ environment
async function loadEnvironment() {
  const box = h.$('cfg-environment');
  h.loading(box);
  try {
    const env = await h.api('/v1/config/environment');
    box.replaceChildren(
      h.el('p', { class: 'muted' }, 'Where each value comes from. Precedence: the process environment, then ' + (env.shadow_env_path ? env.shadow_env_path + ', then ' : 'the working directory .env, then ') + env.env_path + '. Credentials show only whether they are set.'),
      h.table(['Variable', 'Purpose', 'Set', 'Source', 'In .env', 'Value'], env.variables.map((v) => [
        h.el('span', { class: 'mono' }, v.key), v.purpose || '', h.el('span', { class: 'pill ' + (v.set ? 'ok' : 'na') }, v.set ? 'yes' : v.placeholder ? 'placeholder' : 'no'),
        (v.source || '') + (v.restart_only ? ' (read at start-up)' : ''), v.in_env_file ? 'yes' : 'no',
        v.secret ? (v.set ? MASK : '') : (v.differs ? 'process: ' + fmt(v.process_value) + ' · .env: ' + fmt(v.file_value) : fmt(v.process_value ?? v.file_value)),
      ])),
      h.el('p', { class: 'muted small' }, 'Edit values in the .env tab or under API keys. A value set in the shell or service that started the server wins over .env until you unset it there and restart.'));
  } catch (err) { box.replaceChildren(h.errorBox(err)); }
}

// ------------------------------------------------------------------ history and rollback
async function loadHistory() {
  const box = h.$('cfg-history');
  h.loading(box);
  let hist;
  try { hist = await h.api('/v1/config/history?file=' + cfg.historyFile); } catch (err) { box.replaceChildren(h.errorBox(err)); return; }
  const pick = h.el('select', {}, h.el('option', { value: 'config' }, 'config.yaml'), h.el('option', { value: 'env' }, '.env'));
  pick.value = cfg.historyFile;
  pick.addEventListener('change', () => { cfg.historyFile = pick.value; loadHistory(); });
  const detail = h.el('div', {});
  const rows = hist.versions.map((v) => {
    const view = h.el('button', { type: 'button' }, 'Compare');
    view.addEventListener('click', () => showVersion(v, hist, detail));
    return [v.created_at, v.reason + (v.source ? ' · ' + v.source : ''), v.size + ' B', h.el('span', { class: 'mono' }, short(v.sha256)) , v.matches_current ? 'same as now' : '', view];
  });
  box.replaceChildren(h.el('div', { class: 'row' }, h.el('label', { class: 'inline' }, 'File ', pick),
    h.el('span', { class: 'muted small' }, 'A copy is kept before every save and rollback (last ' + hist.keep + ' per file) in ' + hist.history_dir + '. Setup wizard backups are listed too.')),
  rows.length ? h.table(['Saved', 'Why', 'Size', 'sha256', '', ''], rows) : h.el('p', { class: 'muted' }, 'No earlier versions yet.'), detail);
}

async function showVersion(v, hist, detail) {
  h.loading(detail);
  let d;
  try { d = await h.api('/v1/config/history/diff?version=' + encodeURIComponent(v.id)); } catch (err) { detail.replaceChildren(h.errorBox(err)); return; }
  const confirm = h.el('input', { type: 'checkbox' });
  const restore = h.el('button', { type: 'button', class: 'primary' }, 'Restore this version');
  const out = h.el('div', {});
  restore.disabled = true;
  confirm.addEventListener('change', () => { restore.disabled = !confirm.checked; });
  restore.addEventListener('click', async () => {
    restore.disabled = true;
    try {
      const res = await h.api('/v1/config/rollback', { version: v.id, expected_sha256: d.current_sha256, confirm: true, allow_invalid: !d.validation.ok });
      msg(out, 'enqueued', res.written ? 'Restored' : 'Already the current version', [res.backup ? 'The version it replaced was backed up first (' + res.backup.id + ').' : '', ...applyNotes(res.apply)].filter(Boolean));
      if (res.apply && res.apply.reload_applies) out.append(reloadButton());
      cfg.raw[v.file] = null; cfg.fields = [];
      loadOverview();
    } catch (err) { out.replaceChildren(h.errorBox(err)); restore.disabled = false; }
  });
  detail.replaceChildren(h.el('div', { class: 'box' }, h.el('h4', {}, 'Current file → version of ' + v.created_at),
    diffView(d.diff), validationList(d.validation),
    canSave() && !d.diff.startsWith('(diff hidden') && d.diff ? [h.el('label', { class: 'inline' }, confirm, 'Replace the current ' + (v.file === 'env' ? '.env' : 'config.yaml') + ' with this version (the current one is backed up first)' + (d.validation.ok ? '' : ', although it does not validate today')),
      h.el('div', { class: 'row' }, restore)] : null, out));
}

// ------------------------------------------------------------------ panel
export async function loadConfigPanel() {
  try { await loadOverview(); } catch (err) { h.showError(err); return; }
  renderTabs(); showTab();
}

export function initConfigPanel(helpers) {
  h = helpers;
  if (cfg.bound) return;
  cfg.bound = true;
  h.$('cfg-refresh').addEventListener('click', () => {
    if (anyDirty()) h.setStatus('Unsaved edits are kept; discard them to load the files again.');
    for (const f of ['config', 'env']) if (!dirty(f)) cfg.raw[f] = null;
    if (!dirty('settings')) cfg.fields = [];
    loadConfigPanel();
  });
  h.$('cfg-reload').addEventListener('click', reloadStudio);
  h.$('cfg-filter').addEventListener('input', renderSettings);
  h.$('cfg-settings-review').addEventListener('click', reviewSettings);
  h.$('cfg-settings-discard').addEventListener('click', () => { cfg.edits.clear(); cfg.unset.clear(); renderTabs(); renderSettings(); h.$('cfg-settings-preview').replaceChildren(); });
  for (const file of ['config', 'env']) {
    const ta = h.$('cfg-ta-' + file);
    ta.addEventListener('input', () => onRawInput(file));
    ta.addEventListener('scroll', () => syncScroll(file));
    ta.addEventListener('keydown', (ev) => {
      if (ev.key === 'Tab' && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey) { // two spaces, never a tab (YAML forbids tabs)
        ev.preventDefault();
        ta.setRangeText('  ', ta.selectionStart, ta.selectionEnd, 'end');
        onRawInput(file);
      }
    });
    h.$('cfg-raw-review-' + file).addEventListener('click', () => reviewAndSave(h.$('cfg-raw-preview-' + file), { file, text: cfg.raw[file].text },
      file === 'env' ? '.env' : 'config.yaml', async () => { cfg.raw[file] = null; cfg.fields = []; renderTabs(); await loadRaw(file); await loadOverview(); }));
    h.$('cfg-raw-discard-' + file).addEventListener('click', () => {
      const r = cfg.raw[file]; if (!r) return;
      r.text = r.loaded.text; ta.value = r.text; r.validation = r.loaded.validation;
      h.$('cfg-raw-preview-' + file).replaceChildren(); renderTabs(); renderRaw(file);
    });
  }
  window.addEventListener('beforeunload', (ev) => { if (anyDirty()) { ev.preventDefault(); ev.returnValue = ''; } });
}
