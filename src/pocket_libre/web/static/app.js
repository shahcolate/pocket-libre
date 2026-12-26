'use strict';

// ── Helpers ───────────────────────────────────────

const $ = id => document.getElementById(id);
const audio = $('audio');

// Everything that isn't written in this file goes through escapeHtml before it
// reaches innerHTML. Transcripts and model output come from recorded audio, and
// device values come over the air, so all of it is untrusted.
function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

const icon = name => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const keyOf = r => `${r.date}/${r.timestamp}`;
const apiPath = key => key.split('/').map(encodeURIComponent).join('/');
const recLink = key => `#/library/${apiPath(key)}`;
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;

function clock(s) {
  s = Math.max(0, Math.floor(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, pad = n => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

function length(s, estimated) {
  const text = s < 60 ? `${Math.round(s)} sec` : s < 3600 ? `${Math.round(s / 60)} min`
    : `${Math.floor(s / 3600)} h ${Math.round(s % 3600 / 60)} min`;
  return (estimated ? 'about ' : '') + text;
}

const fileSize = b => b < 1e6 ? `${Math.max(1, Math.round(b / 1e3))} KB` : `${(b / 1e6).toFixed(1)} MB`;

// Recording names are in UTC; the page shows local time.
const when = r => r.recorded_at ? new Date(r.recorded_at) : null;
const timeOf = r => when(r)?.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) || '';
const titleOf = r => r.title || (when(r) ? `Recording at ${timeOf(r)}` : r.timestamp);

function dayOf(r) {
  const d = when(r);
  if (!d) return r.date;
  const midnight = x => new Date(x.getFullYear(), x.getMonth(), x.getDate());
  const days = Math.round((midnight(new Date()) - midnight(d)) / 864e5);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days > 1 && days < 7) return d.toLocaleDateString([], { weekday: 'long' });
  return d.toLocaleDateString([], {
    month: 'long', day: 'numeric', ...(d.getFullYear() !== new Date().getFullYear() && { year: 'numeric' }),
  });
}

function byDay(recs, row) {
  let day = null;
  return recs.map(r => {
    const d = dayOf(r), head = d === day ? '' : `<h2 class="day">${escapeHtml(d)}</h2>`;
    day = d;
    return head + row(r);
  }).join('');
}

const empty = (title, text, extra = '') =>
  `<div class="empty"><h2>${escapeHtml(title)}</h2><p>${escapeHtml(text)}</p>${extra}</div>`;
const loading = text => `<div class="empty"><span class="spinner"></span><p>${escapeHtml(text)}</p></div>`;

async function api(path, options) {
  const r = await fetch(path, options);
  const isJson = (r.headers.get('content-type') || '').includes('json');
  const body = isJson ? await r.json() : await r.text();
  if (!r.ok) {
    const detail = isJson && typeof body.detail === 'string' ? body.detail : r.statusText;
    throw Object.assign(new Error(detail || `Request failed (${r.status})`), { status: r.status });
  }
  return body;
}

function toast(msg, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  $('toasts').append(el);
  setTimeout(() => el.remove(), type === 'error' ? 6000 : 3000);
}

// ── State ─────────────────────────────────────────

const state = {
  config: {},
  link: 'idle',          // idle, busy, connected, error
  status: null,          // last /api/device/status
  linkError: '',
  library: null,         // null until the first load
  onDevice: null,
  running: false,        // a sync, download or process is under way
  tab: 'home',
  open: null,            // key of the recording in the reader
};

const configured = () => Boolean(state.config.device?.address);

// The Pocket takes one Bluetooth connection at a time, so requests that open
// one wait for each other instead of failing with "busy".
let deviceQueue = Promise.resolve();
function onDevice(task) {
  const run = deviceQueue.then(task);
  deviceQueue = run.catch(() => {});
  return run;
}

// ── Routes ────────────────────────────────────────

const TABS = ['home', 'library', 'device', 'settings'];

function route() {
  let parts;
  try {
    parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  } catch {
    parts = [];
  }
  const tab = TABS.includes(parts[0]) ? parts[0] : 'home';
  const changed = tab !== state.tab;
  state.tab = tab;
  for (const t of TABS) $(t).hidden = t !== tab;
  document.querySelectorAll('[data-tab]').forEach(a => {
    if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });

  if (tab === 'library') {
    const key = parts.length >= 3 ? `${parts[1]}/${parts[2]}` : null;
    $('library').classList.toggle('reading', Boolean(key));
    if (key) openRecording(key, null);
    else openFirst();
  } else {
    audio.pause();
  }
  if (tab === 'device' && !state.onDevice && configured()) loadDevice();
  else if (tab === 'device') renderDevice();
  if (tab === 'home') renderHome();
  if (changed) {
    window.scrollTo(0, 0);
    if (!state.running) $('activity').hidden = true;      // the last result has been seen
  }
  document.body.dataset.tab = tab;
}

// ── Device status ─────────────────────────────────

function setLink(link, text) {
  state.link = link;
  $('statusDot').className = `dot ${link}`;
  $('statusText').textContent = text;
  if (state.tab === 'home') renderHome();
}

async function refreshStatus() {
  if (!configured()) { location.hash = '#/settings'; return; }
  if (state.running || state.link === 'busy') return;
  setLink('busy', 'Connecting');
  try {
    state.status = await onDevice(() => api('/api/device/status'));
    setLink('connected', `Connected, ${state.status.battery}%`);
  } catch (e) {
    state.linkError = e.message;
    setLink('error', 'Not reachable');
  }
}

// ── Home ──────────────────────────────────────────

function heroText() {
  if (!configured()) {
    return ['Your recordings, on your own computer.',
      'Connect your Pocket once. After that, sync, transcribe and search without the vendor’s cloud.',
      '<a class="btn" href="#/settings">Set up your Pocket</a>'];
  }
  const sync = `<button class="btn" data-act="sync" data-needs-device>Sync new recordings</button>`;
  const see = `<a class="btn ghost" href="#/device">See what’s on it</a>`;
  const latest = state.library?.[0];
  const last = latest ? `Your latest synced recording is from ${dayOf(latest).toLowerCase().replace(/^(\w+day)$/,
    d => ['today', 'yesterday'].includes(d) ? d : d[0].toUpperCase() + d.slice(1))}${when(latest) ? ` at ${timeOf(latest)}` : ''}.` : 'Sync to bring your first recordings over.';
  if (state.link === 'error') {
    return ['Your Pocket is out of reach.', state.linkError,
      '<button class="btn" data-act="refresh-status">Try again</button><a class="btn ghost" href="#/settings">Check settings</a>'];
  }
  if (state.link !== 'connected') return ['Looking for your Pocket.', last, sync + see];
  if (state.status.state === 1) return ['Your Pocket is recording.', 'Sync once it’s done and the new recording comes over with the rest.', sync + see];
  if (state.status.battery <= 15) return ['Your Pocket needs a charge.', last, sync + see];
  return ['Your Pocket is ready.', last, sync + see];
}

function statTiles() {
  const s = state.status, lib = state.library || [], gb = mb => (mb / 1024).toFixed(mb < 10240 ? 1 : 0);
  const hours = lib.reduce((n, r) => n + r.duration_s, 0) / 3600;
  const tiles = [];
  if (s) {
    tiles.push([`${s.battery}<small>%</small>`, 'Battery']);
    if (s.storage_total_mb > 0) {
      tiles.push([`${gb(s.storage_total_mb - s.storage_used_mb)}<small>GB</small>`, 'Free on device']);
    }
    tiles.push([escapeHtml(s.firmware), 'Firmware']);
  }
  tiles.push([lib.length.toLocaleString(), lib.length === 1 ? 'Recording in your library' : 'Recordings in your library']);
  if (!s && lib.length) {
    tiles.push([hours < 1 ? `${Math.round(hours * 60)}<small>min</small>` : `${hours.toFixed(1)}<small>hours</small>`, 'Recorded']);
    tiles.push([lib.filter(r => r.has_transcript).length.toLocaleString(), 'Transcribed']);
    tiles.push([lib.filter(r => r.has_summary).length.toLocaleString(), 'Summarized']);
  }
  return tiles.map(([v, l]) => `<div><b>${v}</b><span>${l}</span></div>`).join('');
}

function renderHome() {
  const hour = new Date().getHours();
  const hello = hour < 5 ? 'Good night' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
  const [title, lede, actions] = heroText();
  const lib = state.library || [];
  const light = state.link === 'connected' ? (state.status.state === 1 ? 'rec' : 'on') : state.link === 'error' ? 'off' : 'on';
  const showStats = state.status || lib.length;

  const sameHero = document.querySelector('.object');
  if (!sameHero) {
    $('home').innerHTML = `<div class="hero"><div id="heroText"></div>
      <div class="object" id="object" aria-hidden="true"><div><img src="/static/device.webp" alt="" width="900" height="990"><i></i></div></div></div>
      <div id="homeRest"></div>`;
  }
  $('object').className = `object ${light}`;
  $('heroText').innerHTML = `<p class="hello">${hello}</p><h1>${escapeHtml(title)}</h1><p class="lede">${escapeHtml(lede)}</p><div class="actions">${actions}</div>`;
  $('homeRest').innerHTML = (showStats ? `<div class="stats glass">${statTiles()}</div>` : '') + latestHtml(lib);
  updateBusy();
  drawLatest(lib[0]);
}

function latestHtml(lib) {
  if (!lib.length) return '';
  const [first, ...rest] = lib;
  const todo = (state.todo || []).slice(0, 4);
  return `<div class="duo ${todo.length ? '' : 'solo'}">
    <section><div class="sec"><h2>Latest</h2></div>
      <a class="feature glass" href="${recLink(keyOf(first))}">
        <span class="meta">${escapeHtml(dayOf(first))}${when(first) ? `, ${timeOf(first)}` : ''} · ${length(first.duration_s, first.duration_estimated)}</span>
        <span class="t">${escapeHtml(titleOf(first))}</span>
        ${first.preview ? `<p>${escapeHtml(first.preview)}</p>` : ''}
        <canvas id="latestWave" aria-hidden="true"></canvas>
      </a></section>
    ${todo.length ? `<section><div class="sec"><h2>To follow up</h2></div><ul class="todo glass">${todo.map(t =>
      `<li><a href="${recLink(t.key)}">${escapeHtml(t.task)}<small>${escapeHtml([t.owner, t.deadline].filter(Boolean).join(', '))}</small></a></li>`).join('')}</ul></section>` : ''}
  </div>
  ${rest.length ? `<section class="earlier"><div class="sec"><h2>Earlier</h2><a href="#/library">All recordings</a></div>${rest.slice(0, 5).map(r => `
    <a class="row" href="${recLink(keyOf(r))}"><span class="grow"><span class="t">${escapeHtml(titleOf(r))}</span>
      ${r.preview ? `<span class="d">${escapeHtml(r.preview)}</span>` : ''}</span>
      ${r.has_transcript ? '' : '<span class="badge new">Not transcribed</span>'}
      <span class="end">${escapeHtml(dayOf(r))}</span></a>`).join('')}</section>` : ''}`;
}

async function drawLatest(rec) {
  const canvas = $('latestWave');
  if (!canvas || !rec) return;
  const paint = peaks => { if (canvas.isConnected) drawWave(canvas, peaks, { alpha: 0.85, color: () => '#C9D6FF' }); };
  paint(null);
  paint(await loadPeaks(rec));
}

// Action items from the newest recordings, for the home page.
async function loadTodo() {
  const recent = (state.library || []).filter(r => r.has_entities).slice(0, 5);
  const found = await Promise.all(recent.map(r => api(`/api/local/${apiPath(keyOf(r))}/analyses`).catch(() => null)));
  state.todo = found.flatMap((a, i) => list(a?.entities?.action_items)
    .map(item => typeof item === 'string' ? { task: item } : item)
    .filter(item => item?.task)
    .map(item => ({ key: keyOf(recent[i]), task: item.task, owner: item.owner, deadline: item.deadline })));
  if (state.tab === 'home' && state.todo.length) renderHome();
}

const list = v => Array.isArray(v) ? v : [];

// ── Library ───────────────────────────────────────

let hitsByRec = {};
let query = '';

async function loadLibrary() {
  try {
    state.library = await api('/api/local/recordings');
  } catch (e) {
    state.library ??= [];
    toast(`Could not load the library: ${e.message}`, 'error');
  }
  state.library.sort((a, b) => (b.recorded_at || b.date).localeCompare(a.recorded_at || a.date));
  renderShelf();
  if (state.tab === 'home') renderHome();
  if (state.tab === 'device') renderDevice();
  loadTodo();
}

function renderShelf() {
  const recs = state.library;
  if (!recs) return;
  const q = query.toLowerCase();
  const shown = recs.filter(r => !q || hitsByRec[keyOf(r)]
    || `${titleOf(r)} ${r.preview || ''} ${dayOf(r)} ${keyOf(r)}`.toLowerCase().includes(q));
  $('localRecordings').innerHTML = shown.length ? byDay(shown, itemHtml)
    : q ? empty('Nothing found', `No recording mentions “${query}”.`)
      : empty('No recordings yet', 'Sync your Pocket and they show up here.', '<a class="btn small" href="#/device">Open device</a>');
  markOpen();
}

function itemHtml(r) {
  const key = keyOf(r), hits = hitsByRec[key] || [];
  return `<div class="item" data-key="${escapeHtml(key)}"><a href="${recLink(key)}">
      <span class="t">${escapeHtml(titleOf(r))}</span>
      ${r.preview && !hits.length ? `<span class="p">${escapeHtml(r.preview)}</span>` : ''}
      <span class="meta"><span>${[r.title && timeOf(r), length(r.duration_s, r.duration_estimated)].filter(Boolean).join(' · ')}</span>
      ${r.has_transcript ? '' : '<span class="badge new">New</span>'}</span></a>
    ${hits.length ? `<div class="hits">${hits.slice(0, 5).map(h => `
      <button data-act="hit" data-key="${escapeHtml(key)}" data-at="${Number(h.offset_s) || 0}" title="Play from here">
        ${h.clock ? `<span class="ts">${escapeHtml(h.clock)}</span>` : ''} ${h.speaker ? `${escapeHtml(h.speaker)}: ` : ''}${highlightSpans(h.text, h.spans)}</button>`).join('')}
      ${hits.length > 5 ? `<div class="meta">and ${hits.length - 5} more</div>` : ''}</div>` : ''}</div>`;
}

function markOpen() {
  document.querySelectorAll('.item').forEach(el => el.classList.toggle('on', el.dataset.key === state.open));
}

let searchTimer = null;
let searchSeq = 0;

async function runLibrarySearch() {
  const raw = $('librarySearch').value.trim();
  const seq = ++searchSeq;
  const found = {};
  if (raw.length >= 2) {
    try {
      const { hits } = await api('/api/search?' + new URLSearchParams({ q: raw, limit: 300 }));
      for (const h of hits) (found[keyOf(h)] ||= []).push(h);
    } catch (e) {
      toast(`Search failed: ${e.message}`, 'error');
    }
  }
  if (seq !== searchSeq) return;      // a newer search has started
  query = raw;
  hitsByRec = found;
  renderShelf();
}

function highlightSpans(text, spans) {
  // Spans count code points, as Python does.
  const chars = Array.from(text);
  let out = '', pos = 0;
  for (const [start, end] of spans) {
    out += escapeHtml(chars.slice(pos, start).join(''));
    out += '<mark>' + escapeHtml(chars.slice(start, end).join('')) + '</mark>';
    pos = end;
  }
  return out + escapeHtml(chars.slice(pos).join(''));
}

// ── Reader ────────────────────────────────────────

const narrow = matchMedia('(max-width: 900px)');
const chats = {};        // key -> [{ who, html }]
let reader = null;       // { key, rec, lines, colors, summary, analyses, peaks, tab }
let openSeq = 0;

function openFirst() {
  if (narrow.matches) { closeReader(); return; }
  if (!state.library) { $('reader').innerHTML = loading('Opening your library'); return; }
  if (state.library.length) openRecording(state.open || keyOf(state.library[0]), null);
  else $('reader').innerHTML = empty('Nothing here yet', 'Recordings you sync are kept as ordinary files on this computer, with their transcripts beside them.');
}

function closeReader() {
  audio.pause();
  state.open = null;
  reader = null;
  openSeq++;
  markOpen();
}

async function openRecording(key, at) {
  if (reader?.key === key && !reader.stale) {
    if (at != null) playFrom(at);
    return;
  }
  const seq = ++openSeq, tab = reader?.key === key ? reader.tab : 'summary';
  const sameAudio = reader?.key === key;
  state.open = key;
  markOpen();
  if (!sameAudio) {
    audio.pause();
    $('reader').innerHTML = loading('Opening');
  }

  if (!state.library) await libraryReady;
  const base = `/api/local/${apiPath(key)}`;
  const [analyses, transcript, summary] = await Promise.all(
    ['analyses', 'transcript', 'summary'].map(kind => api(`${base}/${kind}`).catch(() => null)));
  if (seq !== openSeq) return;

  const rec = state.library.find(r => keyOf(r) === key);
  if (!rec) {
    reader = null;
    $('reader').innerHTML = empty('Recording not found', 'It may have been moved or deleted.', '<a class="btn small" href="#/library">Back to the library</a>');
    return;
  }
  const lines = transcript ? parseTranscript(transcript) : [];
  const voices = [...new Set(lines.map(l => l.speaker).filter(Boolean))];
  reader = {
    key, rec, lines, voices, tab, transcript, peaks: null,
    analyses: analyses || {},
    summary: summary ? cleanSummary(summary, Boolean(transcript)) : null,
    color: name => `var(--s${Math.max(0, voices.indexOf(name)) % 5})`,
  };
  if (!sameAudio) {
    audio.src = `${base}/audio`;
    audio.playbackRate = rate;
  }
  renderReader();
  $('reader').classList.remove('in');
  void $('reader').offsetWidth;
  $('reader').classList.add('in');
  if (narrow.matches) window.scrollTo(0, 0);
  if (at != null) playFrom(at);

  const peaks = await loadPeaks(rec);
  if (reader?.key === key) { reader.peaks = peaks; paintPlayer(); }
}

// The saved file also carries a title line and the whole transcript, which has
// its own tab here.
function cleanSummary(md, dropTranscript) {
  md = md.replace(/^# .*\n+/, '');
  return dropTranscript ? md.replace(/\n+(---\n+)?## Full Transcript\n[\s\S]*$/, '').trim() : md.trim();
}

function parseTranscript(raw) {
  // Lines look like: [00:15] Speaker 1: Some text. Minutes pass 99 in long ones.
  return raw.split('\n').filter(l => l.trim()).map(l => {
    const m = l.match(/^\[(\d+):(\d{2})\]\s*([^:]{1,80}?):\s?(.*)$/);
    return m ? { at: m[1] * 60 + +m[2], speaker: m[3].trim(), text: m[4].trim() } : { at: null, speaker: '', text: l.trim() };
  });
}

function renderReader() {
  const { key, rec, lines, voices, color } = reader;
  const date = when(rec)?.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }) || rec.date;
  $('reader').innerHTML = `
    <a class="back" href="#/library">${icon('back')}Library</a>
    <p class="meta">${escapeHtml(date)}${rec.title && when(rec) ? `, ${timeOf(rec)}` : ''}</p>
    <h1>${escapeHtml(titleOf(rec))}</h1>
    <div class="player glass">
      <div class="wave" id="wave" role="slider" tabindex="0" aria-label="Position in the recording" aria-valuemin="0"><canvas></canvas></div>
      <div class="controls">
        <button class="play" id="playBtn" data-act="play" aria-label="Play">${icon('play')}</button>
        <button class="icon-btn" data-act="skip" data-by="-15" aria-label="Back 15 seconds">${icon('rewind')}</button>
        <button class="icon-btn" data-act="skip" data-by="15" aria-label="Forward 15 seconds">${icon('forward')}</button>
        <button class="rate" data-act="rate" aria-label="Playback speed">${rate}×</button>
        <span class="time" id="time"></span>
        ${voices.length > 1 ? `<div class="voices">${voices.slice(0, 6).map(v => `<span style="--c:${color(v)}">${escapeHtml(v)}</span>`).join('')}</div>` : ''}
      </div>
    </div>
    ${lines.length ? `<div class="seg" role="tablist">${[['summary', 'Summary'], ['transcript', 'Transcript'], ['map', 'Mind map'], ['ask', 'Ask']]
      .map(([id, label]) => `<button role="tab" data-act="reader-tab" data-tab-id="${id}" aria-selected="${id === reader.tab}">${label}</button>`).join('')}</div>
      <div id="pane" role="tabpanel"></div>`
      : `${reader.summary ? `<div class="prose block">${renderMarkdown(reader.summary)}</div>` : ''}
        ${empty('Not transcribed yet', 'Whisper runs on this computer. The first run downloads the model.',
          `<button class="btn" data-act="process" data-key="${escapeHtml(key)}">Transcribe and summarize</button>`)}`}`;
  if (lines.length) renderPane();
  updateBusy();
  paintPlayer();
}

function renderPane() {
  const pane = { summary: summaryPane, transcript: transcriptPane, map: mapPane, ask: askPane }[reader.tab];
  document.querySelectorAll('[data-tab-id]').forEach(b => b.setAttribute('aria-selected', b.dataset.tabId === reader.tab));
  $('pane').innerHTML = pane();
  if (reader.tab === 'map') drawBranches();
  if (reader.tab === 'transcript') { nowLine = null; markNow(); }
}

function summaryPane() {
  const { summary, analyses, rec } = reader;
  let html = summary ? `<div class="prose">${renderMarkdown(summary)}</div>` : '';

  const quotes = list(analyses.key_quotes?.quotes).filter(q => q?.quote);
  if (quotes.length) {
    html += `<section class="block"><h2>In their words</h2>${quotes.map(q => `<figure class="quote"><blockquote>“${escapeHtml(q.quote)}”</blockquote>
      <figcaption>${escapeHtml(q.speaker)} ${q.timestamp ? linkTimes(escapeHtml(`[${String(q.timestamp).replace(/[[\]]/g, '')}]`)) : ''}
      ${q.context ? `<br>${escapeHtml(q.context)}` : ''}</figcaption></figure>`).join('')}</section>`;
  }

  // Skip what the summary already lists under its own heading.
  const has = re => summary && re.test(summary);
  const sections = [
    ['Action items', has(/^#+ .*action items/im) ? [] : analyses.entities?.action_items],
    ['Decisions', has(/^#+ .*decisions/im) ? [] : analyses.entities?.decisions],
    ['People', analyses.entities?.people],
    ['Organizations', analyses.entities?.organizations],
    ['Topics', analyses.entities?.topics],
    ['Dates and deadlines', analyses.entities?.dates],
  ].map(([label, items]) => [label, list(items).map(itemText).filter(Boolean)]).filter(([, items]) => items.length);
  if (sections.length) {
    html += `<section class="block facts">${sections.map(([label, items]) =>
      `<div><h3>${label}</h3><ul>${items.map(t => `<li>${escapeHtml(t)}</li>`).join('')}</ul></div>`).join('')}</section>`;
  }

  for (const [name, text] of Object.entries(analyses)) {
    if (name.startsWith('custom_')) {
      html += `<section class="block"><h2>${escapeHtml(name.slice(7))}</h2><div class="prose">${renderMarkdown(String(text))}</div></section>`;
    }
  }

  const key = escapeHtml(reader.key);
  if (!html) html = empty('No summary yet', 'Add a language model in Settings, then process this recording again.');
  html += '<div class="foot-actions">';
  if (summary) html += '<button class="btn ghost small" data-act="copy" data-what="summary">Copy summary</button>';
  if (!rec.has_entities) html += `<button class="btn ghost small" data-act="analyze" data-key="${key}">Find people, topics and tasks</button>`;
  if (!summary) html += `<button class="btn small" data-act="process" data-key="${key}">Process again</button>`;
  return html + '</div>';
}

function itemText(item) {
  if (typeof item === 'string') return item;
  if (item?.task) return `${item.owner ? item.owner + ': ' : ''}${item.task}${item.deadline ? ` (${item.deadline})` : ''}`;
  return item ? JSON.stringify(item) : '';
}

function transcriptPane() {
  // One block per turn, so a speaker is named once and not on every line.
  const turns = [];
  reader.lines.forEach((line, i) => {
    const last = turns[turns.length - 1];
    if (last && last.speaker === line.speaker) last.lines.push([line, i]);
    else turns.push({ speaker: line.speaker, lines: [[line, i]] });
  });
  return turns.map(t => `<div class="turn"><b style="--c:${reader.color(t.speaker)}">${escapeHtml(t.speaker)}</b><div>${t.lines.map(([l, i]) =>
    `<button class="said" data-act="said" data-i="${i}" ${l.at == null ? 'disabled' : 'title="Play from here"'}>${l.at == null ? '' : `<span class="ts">${clock(l.at)}</span>`}<span>${escapeHtml(l.text)}</span></button>`).join('')}</div></div>`).join('')
    + '<div class="foot-actions"><button class="btn ghost small" data-act="copy" data-what="transcript">Copy transcript</button></div>';
}

function mapPane() {
  const map = reader.analyses.mind_map, branches = list(map?.branches);
  if (!branches.length) {
    const on = analysisSettings().includes('mind_map');
    return empty('No mind map yet', on ? 'Your language model can draw one from the transcript.'
      : 'Mind maps are switched off in Settings. This turns them on and draws the first one.',
    `<button class="btn" data-act="analyze" data-key="${escapeHtml(reader.key)}" data-want="mind_map">Draw the mind map</button>`);
  }
  const leaf = l => typeof l === 'string' ? l : l?.label || JSON.stringify(l);
  return `<div class="map" id="map"><svg aria-hidden="true"></svg><div class="root">${escapeHtml(map.topic || titleOf(reader.rec))}</div>
    <div class="branches">${branches.map((b, i) => `<div class="branch" style="--c:var(--s${i % 5})"><b>${escapeHtml(b?.label)}</b>
      <ul>${list(b?.children).map(l => `<li>${escapeHtml(leaf(l))}</li>`).join('')}</ul></div>`).join('')}</div></div>`;
}

function drawBranches() {
  const map = $('map');
  if (!map) return;
  const box = map.getBoundingClientRect(), svg = map.querySelector('svg');
  const side = (el, right) => {
    const r = el.getBoundingClientRect();
    return [(right ? r.right : r.left) - box.left, r.top + r.height / 2 - box.top];
  };
  const curve = ([x1, y1], [x2, y2], color) => {
    const mid = (x1 + x2) / 2;
    return `<path d="M${x1} ${y1}C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}" style="stroke:${color}"/>`;
  };
  const root = side(map.querySelector('.root'), true);
  svg.innerHTML = [...map.querySelectorAll('.branch')].map((el, i) => {
    const b = el.querySelector('b'), color = `var(--s${i % 5})`;
    return curve(root, side(b, false), color) + [...el.querySelectorAll('li')].map(li => curve(side(b, true), side(li, false), color)).join('');
  }).join('');
}

function askPane() {
  const chat = chats[reader.key] || [];
  const ideas = ['What did we agree on?', 'What do I need to do next?', 'What was left open?'];
  return `<div class="chat">
    ${chat.length ? chat.map(m => m.who === 'you' ? `<div class="bubble">${m.html}</div>` : `<div class="reply prose ${m.who === 'error' ? 'error' : ''}">${m.html}</div>`).join('')
      : `<p class="sub">Ask anything about this recording. Your language model answers from the transcript.</p>
        <div class="ideas">${ideas.map(q => `<button class="btn ghost small" data-act="idea">${q}</button>`).join('')}</div>`}
    <form class="ask" id="askForm"><input id="askInput" aria-label="Your question" placeholder="Ask about this recording" autocomplete="off"><button class="btn small">Ask</button></form></div>`;
}

async function sendChat(question) {
  const key = reader.key, chat = chats[key] ||= [];
  if (!question || chat.pending) return;
  chat.pending = true;
  const answer = { who: 'ai', html: '<span class="spinner"></span>' };
  chat.push({ who: 'you', html: escapeHtml(question) }, answer);
  const redraw = () => {
    if (reader?.key !== key || reader.tab !== 'ask' || !$('pane')) return;
    const draft = $('askInput')?.value || '';
    renderPane();
    $('askInput').value = draft;
    $('askInput').focus();
  };
  $('askInput').value = '';
  redraw();
  try {
    const { response } = await api(`/api/chat/${apiPath(key)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: question }),
    });
    answer.html = linkTimes(renderMarkdown(response || 'No answer came back.'));
  } catch (e) {
    answer.who = 'error';
    answer.html = `<p>${escapeHtml(e.message)}</p>`;
  }
  chat.pending = false;
  redraw();
}

const analysisSettings = () => (state.config.analysis?.enabled ?? 'summary,entities').split(',').map(s => s.trim()).filter(Boolean);

async function runAnalysis(btn, key, want) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>Working';
  try {
    const enabled = analysisSettings();
    if (want && !enabled.includes(want)) {
      const next = [...enabled, want].join(',');
      await putConfig({ analysis: { enabled: next } });
      (state.config.analysis ||= {}).enabled = next;
      fillAnalysis();
    }
    const { count } = await api(`/api/analyze/${apiPath(key)}`, { method: 'POST' });
    if (!count) toast('The model returned nothing to add', 'error');
    await reloadOpen(key);
  } catch (e) {
    toast(e.message, 'error');
  }
  if (btn.isConnected) { btn.disabled = false; btn.textContent = label; }
}

// New files on disk for `key`: read the library and the open recording again.
async function reloadOpen(key) {
  await loadLibrary();
  if (reader && (!key || reader.key === key)) {
    reader.stale = true;
    if (state.tab === 'library') await openRecording(reader.key, null);
  }
}

// Turns [02:15] into a button that plays from there. Takes escaped HTML.
const linkTimes = html => html.replace(/\[(\d{1,3}):(\d{2})\]/g, (all, m, s) =>
  `<button class="tsb" data-act="seek" data-at="${m * 60 + +s}">${m}:${s}</button>`);

function renderMarkdown(md) {
  // Escape FIRST. The input is model-generated text derived from recorded
  // audio, so it is untrusted: without this, a transcript containing
  // `<img src=x onerror=...>` executes when the summary is displayed.
  const inline = s => s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>');
  const out = [];
  let open = null, para = [];
  const flush = () => {
    if (para.length) out.push(`<p>${para.join('<br>')}</p>`);
    para = [];
  };
  const close = () => { flush(); if (open) out.push(`</${open}>`); open = null; };
  for (const line of escapeHtml(md).split('\n')) {
    let m;
    if (!line.trim()) { flush(); continue; }
    if ((m = line.match(/^(#{1,6})\s+(.+)$/))) {
      close();
      const level = Math.min(4, Math.max(2, m[1].length));
      out.push(`<h${level}>${inline(m[2])}</h${level}>`);
    } else if (/^\s*([-*_]\s*){3,}$/.test(line)) {
      close();
      out.push('<hr>');
    } else if ((m = line.match(/^\s*(?:([-*+])|\d+[.)])\s+(.+)$/))) {
      const kind = m[1] ? 'ul' : 'ol';
      flush();
      if (open !== kind) { close(); out.push(`<${kind}>`); open = kind; }
      out.push(`<li>${inline(m[2])}</li>`);
    } else {
      if (open) close();
      para.push(inline(line.trim()));
    }
  }
  close();
  return out.join('');
}

// ── Player ────────────────────────────────────────

const RATES = [1, 1.25, 1.5, 2, 0.75];
const BUCKETS = 600;
// Decoding needs about 8 times the file's size in memory; past an hour of
// audio the page keeps the plain bar instead.
const MAX_DECODE = 16e6;
const peakCache = new Map();
let rate = 1;
let nowLine = null;

function loadPeaks(rec) {
  const key = `${keyOf(rec)}:${rec.size_bytes}`;
  if (!peakCache.has(key)) peakCache.set(key, decodePeaks(rec).catch(() => null));
  return peakCache.get(key);
}

async function decodePeaks(rec) {
  if (!rec.size_bytes || rec.size_bytes > MAX_DECODE) return null;
  const r = await fetch(`/api/local/${apiPath(keyOf(rec))}/audio`);
  if (!r.ok) return null;
  const sound = await new OfflineAudioContext(1, 1, 8000).decodeAudioData(await r.arrayBuffer());
  const data = sound.getChannelData(0), step = data.length / BUCKETS, peaks = new Float32Array(BUCKETS);
  for (let b = 0; b < BUCKETS; b++) {
    let sum = 0, n = 0;
    for (let i = Math.floor(b * step), end = Math.floor((b + 1) * step); i < end; i += 2) { sum += data[i] * data[i]; n++; }
    peaks[b] = Math.sqrt(sum / (n || 1));
  }
  const loudest = Math.max(...peaks);
  return loudest > 0 ? peaks.map(p => (p / loudest) ** 0.7) : null;
}

const cssColors = {};
function resolveColor(c) {
  const name = c.match(/^var\((.+)\)$/)?.[1];
  return name ? cssColors[name] ||= getComputedStyle(document.documentElement).getPropertyValue(name).trim() : c;
}

// Rounded bars around the middle line. `color(fraction)` tints each one.
function drawWave(canvas, peaks, { color, played = 1, alpha = 1 }) {
  const w = canvas.clientWidth, h = canvas.clientHeight, dpr = devicePixelRatio || 1;
  if (!w) return;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const g = canvas.getContext('2d'), gap = 5, bar = 3, n = Math.floor((w + gap - bar) / gap);
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  for (let i = 0; i < n; i++) {
    let v = 0;
    if (peaks) {
      const from = Math.floor(i / n * peaks.length), to = Math.max(from + 1, Math.floor((i + 1) / n * peaks.length));
      for (let k = from; k < to; k++) v = Math.max(v, peaks[k]);
    }
    const tall = Math.max(bar, v * h);
    g.globalAlpha = (i + 0.5) / n <= played ? alpha : 0.32;
    g.fillStyle = resolveColor(color((i + 0.5) / n));
    g.beginPath();
    g.roundRect(i * gap, (h - tall) / 2, bar, tall, bar / 2);
    g.fill();
  }
}

const total = () => Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : reader?.rec.duration_s || 0;

function lineAt(t) {
  let found = -1;
  for (let i = 0; i < reader.lines.length; i++) {
    if (reader.lines[i].at != null && reader.lines[i].at <= t + 0.05) found = i;
  }
  return found;
}

function paintPlayer() {
  const wave = $('wave');
  if (!reader || !wave) return;
  const all = total(), t = audio.currentTime;
  const starts = reader.lines.filter(l => l.at != null);
  let i = 0;       // bars are drawn left to right, so one pass over the lines is enough
  drawWave(wave.firstElementChild, reader.peaks, {
    played: all ? t / all : 0,
    color: f => {
      while (i + 1 < starts.length && starts[i + 1].at <= f * all) i++;
      return starts.length ? reader.color(starts[i].speaker) : 'var(--s0)';
    },
  });
  wave.setAttribute('aria-valuemax', Math.round(all));
  wave.setAttribute('aria-valuenow', Math.round(t));
  wave.setAttribute('aria-valuetext', `${clock(t)} of ${clock(all)}`);
  $('time').textContent = `${clock(t)} / ${clock(all)}`;
  const playing = !audio.paused;
  if ($('playBtn').dataset.playing !== String(playing)) {
    $('playBtn').dataset.playing = playing;
    $('playBtn').innerHTML = icon(playing ? 'pause' : 'play');
    $('playBtn').setAttribute('aria-label', playing ? 'Pause' : 'Play');
  }
  markNow();
}

function markNow() {
  if (reader?.tab !== 'transcript') return;
  const i = audio.currentTime > 0 ? lineAt(audio.currentTime) : -1;
  if (i === nowLine) return;
  nowLine = i;
  document.querySelectorAll('.said').forEach(el => el.classList.toggle('now', +el.dataset.i === i));
}

function seekTo(t) {
  const go = () => { audio.currentTime = Math.min(Math.max(0, t), total()); };
  if (audio.readyState >= 1) go(); else audio.addEventListener('loadedmetadata', go, { once: true });
}

const play = () => audio.play().catch(e => { if (e.name === 'NotSupportedError') toast('This recording can’t be played', 'error'); });
function playFrom(t) { seekTo(t); play(); }

for (const type of ['timeupdate', 'play', 'pause', 'seeked', 'loadedmetadata']) audio.addEventListener(type, paintPlayer);

function seekFromPointer(e) {
  const box = $('wave').getBoundingClientRect();
  seekTo((e.clientX - box.left) / box.width * total());
}

// ── Device recordings ─────────────────────────────

let deviceError = '';
let deviceLoading = false;

async function loadDevice() {
  if (deviceLoading || state.running) return;
  if (!configured()) { location.hash = '#/settings'; return; }
  deviceLoading = true;
  deviceError = '';
  renderDevice();
  try {
    state.onDevice = await onDevice(() => api('/api/device/recordings'));
  } catch (e) {
    deviceError = e.message;
  }
  deviceLoading = false;
  renderDevice();
}

function renderDevice() {
  const el = $('deviceRecordings'), recs = state.onDevice;
  updateBusy();
  if (deviceLoading) { el.innerHTML = loading('Asking your Pocket for its recordings'); return; }
  if (!configured()) {
    el.innerHTML = empty('No Pocket set up', 'Add yours in Settings to see what’s on it.', '<a class="btn" href="#/settings">Open Settings</a>');
    return;
  }
  if (deviceError) { el.innerHTML = empty('Could not reach your Pocket', deviceError, '<button class="btn" data-act="load-device">Try again</button>'); return; }
  if (!recs) { el.innerHTML = empty('Not loaded yet', 'Ask your Pocket what it has.', '<button class="btn" data-act="load-device">Load recordings</button>'); return; }
  if (!recs.length) { el.innerHTML = empty('Your Pocket is empty', 'New recordings show up here once you make them.'); return; }

  const local = new Map((state.library || []).map(r => [keyOf(r), r]));
  const sorted = [...recs].sort((a, b) => (b.recorded_at || b.date).localeCompare(a.recorded_at || a.date));
  const fresh = sorted.filter(r => !local.has(keyOf(r))).length;
  $('deviceSummary').textContent = `${plural(recs.length, 'recording')}, ${fresh ? `${fresh.toLocaleString()} not on this computer yet` : 'all on this computer'}.`;

  const s = state.status;
  const gauge = s?.storage_total_mb > 0 ? `<div class="gauge"><span>${(s.storage_used_mb / 1024).toFixed(1)} GB used</span>
    <div><i style="width:${Math.min(100, 100 * s.storage_used_mb / s.storage_total_mb).toFixed(1)}%"></i></div>
    <span>${(s.storage_total_mb / 1024).toFixed(0)} GB</span></div>` : '';
  el.innerHTML = gauge + byDay(sorted, r => {
    const key = keyOf(r), have = local.get(key);
    const title = have?.title || (when(r) ? timeOf(r) : r.timestamp);
    return `<div class="row"><span class="grow"><span class="t">${escapeHtml(title)}</span>
      <span class="d num">${[have?.title && timeOf(r), length(r.duration_s), fileSize(r.estimated_bytes)].filter(Boolean).join(' · ')}</span></span>
      ${have ? `<span class="badge">${icon('check')}In library</span><a class="btn ghost small" href="${recLink(key)}">Open</a>`
        : `<button class="btn ghost small" data-act="download" data-key="${escapeHtml(key)}" data-needs-device>Download</button>
           <button class="btn small" data-act="process" data-key="${escapeHtml(key)}" data-needs-device>Download and transcribe</button>`}</div>`;
  });
  updateBusy();
}

// ── Sync, download and process ────────────────────

const STEP_NAMES = {
  connect: 'Connect', scan: 'Connect', download: 'Download', transcribe: 'Transcribe', diarize: 'Speakers',
  summarize: 'Summarize', analyze: 'Analyze', complete: 'Done', error: 'Problem',
};

function updateBusy() {
  document.querySelectorAll('[data-needs-device],[data-act=process]').forEach(b => { b.disabled = state.running; });
}

function setRunning(running) {
  state.running = running;
  updateBusy();
}

function addStep(steps, list, name, msg, state) {
  if (!steps[name]) {
    const li = document.createElement('li');
    list.appendChild(li);
    steps[name] = li;
  }
  const li = steps[name];
  // Mark previous active steps as done when another step starts or completes
  if (state === 'active' || state === 'done') {
    list.querySelectorAll('li.active').forEach(l => {
      if (l !== li) {
        l.className = 'done';
        l.querySelector('.spinner')?.remove();
        l.insertAdjacentHTML('afterbegin', icon('check'));
      }
    });
  }
  const mark = state === 'active' ? '<span class="spinner"></span>' : icon(state === 'done' ? 'check' : 'alert');
  li.className = state;
  li.innerHTML = `${mark}<strong>${escapeHtml(STEP_NAMES[name.split(':')[0]] || name)}</strong><span class="msg">${escapeHtml(msg)}</span>`;
}

// Follows one server-sent stream in the progress panel until it ends.
function runStream(url, title, { sync = false, onDone } = {}) {
  if (state.running) { toast('Your Pocket is still working on the last thing'); return; }
  setRunning(true);
  const list = $('stepList'), bar = $('activityBar'), steps = {};
  let problems = 0;
  list.innerHTML = '';
  bar.style.width = '0%';
  $('activityTitle').textContent = title;
  $('activity').hidden = false;

  const finish = () => {
    source.close();
    setRunning(false);
    list.querySelectorAll('li.active').forEach(l => {
      l.className = '';
      l.querySelector('.spinner')?.remove();
      l.insertAdjacentHTML('afterbegin', icon('alert'));
    });
  };

  const source = new EventSource(url);
  source.onmessage = async event => {
    const data = JSON.parse(event.data);

    if (data.step === 'error') {
      // A sync carries on with the next recording, so keep every problem listed.
      addStep(steps, list, `error:${problems++}`, data.message, 'error');
      if (!sync) {
        finish();
        $('activityTitle').textContent = 'That didn’t work';
      }
      return;
    }

    if (data.step === 'complete') {
      addStep(steps, list, 'complete', data.message, 'done');
      finish();
      bar.style.width = '100%';
      $('activityTitle').textContent = problems ? 'Finished with problems' : 'All done';
      await reloadOpen();
      onDone?.();
      if (!problems) setTimeout(() => { if (!state.running) $('activity').hidden = true; }, 8000);
      return;
    }

    if (data.recording && data.total) {
      // All downloads come first, then each recording is processed in turn.
      const part = data.step === 'download' ? (data.progress || 0) / 100
        : { transcribe: 0.1, summarize: 0.6, analyze: 0.8 }[data.step] || 0;
      const done = (data.recording - 1 + part) / data.total;
      bar.style.width = `${Math.round(data.step === 'download' ? done * 40 : 40 + done * 60)}%`;
      $('activityTitle').textContent = `${data.step === 'download' ? 'Downloading' : 'Processing'} ${data.recording} of ${data.total}`;
    } else if (data.progress !== undefined) {
      bar.style.width = `${data.progress}%`;
    }
    const name = data.step === 'scan' ? 'connect' : data.step;
    addStep(steps, list, name, data.message || (data.progress !== undefined ? `${data.progress}%` : 'Working'), 'active');
  };
  source.onerror = () => {
    finish();
    addStep(steps, list, `error:${problems++}`, 'The connection to Pocket Libre was lost, or the device is busy.', 'error');
    $('activityTitle').textContent = 'Stopped';
  };
}

function startSyncAll() {
  if (!configured()) { location.hash = '#/settings'; return; }
  // Wait for a status check that is still holding the connection.
  onDevice(async () => runStream('/api/sync-all', 'Syncing', { sync: true, onDone: () => { state.onDevice = null; if (state.tab === 'device') loadDevice(); } }));
}

const startDownload = key => onDevice(async () => runStream(`/api/download/${apiPath(key)}`, 'Downloading'));
const startProcess = key => onDevice(async () => runStream(`/api/process/${apiPath(key)}`, 'Processing'));

// ── Settings ──────────────────────────────────────

const LOCAL_LLMS = ['openai', 'openai-compatible', 'openai_compatible', 'ollama', 'lmstudio', 'lm-studio', 'llamacpp', 'llama.cpp', 'vllm', 'local'];
const provider = () => document.querySelector('input[name=llm]:checked')?.value || 'anthropic';
let dirty = false;

function setDirty(value) {
  dirty = value;
  $('dirtyNote').textContent = value ? 'You have unsaved changes' : '';
}

function fillSecret(id, value, isSet, hint) {
  $(id).value = isSet ? '' : value || '';
  $(id).placeholder = isSet ? `${value} (saved)` : hint;
}

function fillSelect(id, value) {
  if (!value) return;
  const select = $(id);
  // A model set by hand in the config file stays selectable.
  if (![...select.options].some(o => o.value === value)) select.add(new Option(value, value));
  select.value = value;
}

function fillAnalysis() {
  const enabled = analysisSettings();
  document.querySelectorAll('[data-analysis]').forEach(box => { box.checked = enabled.includes(box.dataset.analysis); });
}

async function loadSettings() {
  try {
    state.config = await api('/api/config');
  } catch (e) {
    toast(`Could not load settings: ${e.message}`, 'error');
    return;
  }
  const { device = {}, api: keys = {}, llm = {}, output = {}, defaults = {} } = state.config;
  $('cfgAddress').value = device.address || '';
  $('cfgOutputDir').value = output.directory || '~/Pocket Libre';
  fillSecret('cfgSessionKey', device.session_key, device._session_key_set, '16 characters');
  fillSecret('cfgAnthropicKey', keys.anthropic_key, keys._anthropic_key_set, 'sk-ant-...');
  fillSecret('cfgHfToken', keys.hf_token, keys._hf_token_set, 'hf_...');
  fillSecret('cfgLlmApiKey', llm.api_key, llm._api_key_set, 'Most local servers need none');
  const kind = LOCAL_LLMS.includes((llm.provider || '').toLowerCase()) ? 'openai' : 'anthropic';
  document.querySelector(`input[name=llm][value=${kind}]`).checked = true;
  $('cfgLlmBaseUrl').value = llm.base_url || '';
  $('cfgLlmModel').value = llm.model || '';
  fillSelect('cfgWhisperModel', defaults.whisper_model);
  fillSelect('cfgSummaryStyle', defaults.summary_style);
  fillAnalysis();
  updateLlmFields();
  setDirty(false);
}

function updateLlmFields() {
  const local = provider() === 'openai';
  $('llmApiKeyGroup').hidden = !local;
  $('anthropicKeyGroup').hidden = local;
  $('cfgLlmBaseUrl').placeholder = local ? 'http://localhost:11434/v1' : 'api.anthropic.com';
  $('llmBaseUrlHint').textContent = local
    ? 'The server’s OpenAI-compatible address. Ollama’s is filled in when this is empty.'
    : 'Optional: a proxy that speaks the Anthropic Messages API.';
  $('cfgLlmModel').placeholder = local ? 'qwen3:14b' : 'claude-haiku-4-5';
  $('llmModelHint').textContent = local ? 'Required. For Ollama, a name from “ollama list”.' : 'Leave empty for Claude Haiku.';
}

const putConfig = config => api('/api/config', {
  method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(config),
});

async function saveSettings() {
  const known = [...document.querySelectorAll('[data-analysis]')];
  const names = known.map(b => b.dataset.analysis);
  const config = {
    device: { address: $('cfgAddress').value.trim() },
    api: {},
    llm: { provider: provider(), base_url: $('cfgLlmBaseUrl').value.trim(), model: $('cfgLlmModel').value.trim() },
    output: { directory: $('cfgOutputDir').value.trim() || '~/Pocket Libre' },
    defaults: { whisper_model: $('cfgWhisperModel').value, summary_style: $('cfgSummaryStyle').value },
    analysis: { enabled: [...analysisSettings().filter(a => !names.includes(a)), ...known.filter(b => b.checked).map(b => b.dataset.analysis)].join(',') },
  };
  for (const [id, section, name] of [['cfgSessionKey', 'device', 'session_key'], ['cfgAnthropicKey', 'api', 'anthropic_key'],
    ['cfgHfToken', 'api', 'hf_token'], ['cfgLlmApiKey', 'llm', 'api_key']]) {
    const value = $(id).value.trim();
    if (value) config[section][name] = value;
  }
  try {
    await putConfig(config);
  } catch (e) {
    toast(`Could not save: ${e.message}`, 'error');
    return false;
  }
  await loadSettings();
  await loadLibrary();
  toast('Settings saved');
  return true;
}

async function testConnection() {
  if (dirty && !await saveSettings()) return;
  if (!configured()) { toast('Add your Pocket’s address first', 'error'); return; }
  toast('Connecting to your Pocket');
  await refreshStatus();
  if (state.link === 'connected') toast(`Connected. Battery at ${state.status.battery}%.`);
  else if (state.link === 'error') toast(state.linkError, 'error');
}

async function scanForDevice() {
  const btn = $('scanBtn'), results = $('scanResults');
  btn.disabled = true;
  btn.textContent = 'Scanning';
  results.innerHTML = '<p class="hint">Looking for a Pocket nearby.</p>';
  try {
    const devices = await onDevice(() => api('/api/scan'));
    results.innerHTML = devices.length ? devices.map(d => `<button type="button" data-act="pick-device" data-address="${escapeHtml(d.address)}">
        <span>${escapeHtml(d.name)}<br><small>${escapeHtml(d.address)}</small></span>${d.rssi ? `<small>${escapeHtml(d.rssi)} dBm</small>` : ''}</button>`).join('')
      : '<p class="hint">No Pocket found. Press its button to wake it, and close the vendor app on your phone.</p>';
  } catch (e) {
    results.innerHTML = `<p class="hint">${escapeHtml(e.message)}</p>`;
  }
  btn.disabled = false;
  btn.textContent = 'Scan';
}

// ── Events ────────────────────────────────────────

const ACTIONS = {
  'refresh-status': refreshStatus,
  'load-device': loadDevice,
  sync: startSyncAll,
  download: el => startDownload(el.dataset.key),
  process: el => startProcess(el.dataset.key),
  analyze: el => runAnalysis(el, el.dataset.key, el.dataset.want),
  hit: el => {
    const link = recLink(el.dataset.key);
    if (location.hash !== link) history.pushState(null, '', link);
    $('library').classList.add('reading');
    openRecording(el.dataset.key, +el.dataset.at);
  },
  play: () => audio.paused ? play() : audio.pause(),
  skip: el => seekTo(audio.currentTime + +el.dataset.by),
  rate: el => {
    rate = RATES[(RATES.indexOf(rate) + 1) % RATES.length];
    audio.playbackRate = rate;
    el.textContent = `${rate}×`;
  },
  'reader-tab': el => { reader.tab = el.dataset.tabId; renderPane(); },
  said: el => playFrom(reader.lines[el.dataset.i].at),
  seek: el => playFrom(+el.dataset.at),
  idea: el => sendChat(el.textContent),
  copy: async el => {
    try {
      await navigator.clipboard.writeText(el.dataset.what === 'summary' ? reader.summary : reader.transcript);
      toast('Copied');
    } catch {
      toast('The browser blocked copying', 'error');
    }
  },
  scan: scanForDevice,
  test: testConnection,
  'pick-device': el => { $('cfgAddress').value = el.dataset.address; $('scanResults').innerHTML = ''; setDirty(true); },
  'close-activity': () => { $('activity').hidden = true; },
};

document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (el) ACTIONS[el.dataset.act](el);
});

document.addEventListener('submit', e => {
  e.preventDefault();
  if (e.target.id === 'askForm') sendChat($('askInput').value.trim());
  if (e.target.id === 'settingsForm') saveSettings();
});

$('librarySearch').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runLibrarySearch, 200);
});

$('settingsForm').addEventListener('input', e => {
  if (e.target.name === 'llm') {
    // A model or URL for one provider means nothing to the other.
    $('cfgLlmModel').value = '';
    $('cfgLlmBaseUrl').value = '';
    updateLlmFields();
  }
  setDirty(true);
});

$('reader').addEventListener('pointerdown', e => {
  const wave = e.target.closest('.wave');
  if (!wave) return;
  wave.setPointerCapture(e.pointerId);
  seekFromPointer(e);
  wave.onpointermove = seekFromPointer;
  wave.onpointerup = wave.onpointercancel = () => { wave.onpointermove = null; };
});

document.addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const typing = e.target.closest('input,select,textarea');
  if (e.key === '/' && !typing) {
    e.preventDefault();
    if (state.tab !== 'library' || narrow.matches) location.hash = '#/library';
    setTimeout(() => $('librarySearch').focus());
    return;
  }
  if (state.tab !== 'library' || !reader || typing) return;
  if (e.key === ' ' && !e.target.closest('button,a')) {
    e.preventDefault();
    ACTIONS.play();
  }
  if (e.target.closest('.wave')) {
    const by = { ArrowLeft: -5, ArrowRight: 5, ArrowDown: -5, ArrowUp: 5, PageDown: -30, PageUp: 30 }[e.key];
    if (by) { e.preventDefault(); seekTo(audio.currentTime + by); }
    if (e.key === 'Home') { e.preventDefault(); seekTo(0); }
    if (e.key === 'End') { e.preventDefault(); seekTo(total()); }
  }
});

window.addEventListener('resize', () => {
  paintPlayer();
  if (reader?.tab === 'map') drawBranches();
  if (state.tab === 'home') drawLatest(state.library?.[0]);
});
window.addEventListener('hashchange', route);

// ── Start ─────────────────────────────────────────

const libraryReady = loadSettings().then(() => { route(); return loadLibrary(); });
libraryReady.then(() => {
  if (state.tab === 'library' && !state.open) route();
  if (state.tab === 'device') route();
  document.fonts?.ready.then(() => { if (reader?.tab === 'map') drawBranches(); });
  if (configured()) refreshStatus();
});
