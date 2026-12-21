/* Priorset notes browser. Plain JavaScript, no build step. Every value from the server is escaped
   before it reaches the page: notes are written by agents and must never run as code here. */
'use strict';

(() => {
  const TZ = (Intl.DateTimeFormat().resolvedOptions().timeZone) || 'UTC';
  const main = document.getElementById('main');
  const side = document.getElementById('side');
  const state = { renderId: 0, openTool: null, created: null, confirmDelete: false, range: 90 };

  // --- Helpers ---------------------------------------------------------------------------------

  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ESC[c]);
  const int = (n) => Number(n || 0).toLocaleString();
  const plural = (n, one, many) => `${int(n)} ${n === 1 ? one : (many || one + 's')}`;
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const MARK = { 'Claude Code': 'CC', Codex: 'Cx', Cursor: 'Cu', 'VS Code': 'VS' };
  const mark = (tool) => MARK[tool] || String(tool || '?').slice(0, 2);

  function localDate(iso) { // 'YYYY-MM-DD' as a local date
    const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number);
    return new Date(y, m - 1, d);
  }
  const clock = (d) => d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  function when(iso) {
    if (!iso) return '';
    const d = new Date(iso), now = new Date();
    const mins = Math.round((now - d) / 60000);
    if (mins < 1) return 'just now';
    if (mins < 60) return plural(mins, 'minute') + ' ago';
    const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const days = Math.round((startOf(now) - startOf(d)) / 86400000);
    if (days === 0) return 'today, ' + clock(d);
    if (days === 1) return 'yesterday, ' + clock(d);
    if (days < 7) return DAYS[d.getDay()] + ', ' + clock(d);
    return MONTHS[d.getMonth()] + ' ' + d.getDate() + (d.getFullYear() !== now.getFullYear() ? ', ' + d.getFullYear() : '');
  }
  const shortDate = (d) => MONTHS[d.getMonth()] + ' ' + d.getDate();
  const hourName = (h) => (h % 12 === 0 ? 12 : h % 12) + (h < 12 ? ' AM' : ' PM');

  function toast(message) {
    const el = document.getElementById('toast');
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove('show'), 2200);
  }

  async function api(path, options = {}) {
    const headers = { 'X-Priorset': '1' };
    if (options.body) headers['Content-Type'] = 'application/json';
    const sep = path.includes('?') ? '&' : '?';
    const response = await fetch(path + (options.method ? '' : sep + 'tz=' + encodeURIComponent(TZ)), { ...options, headers });
    let data = {};
    try { data = await response.json(); } catch (_) { /* not JSON */ }
    if (!response.ok) throw new Error(data.error || `The server answered ${response.status}.`);
    return data;
  }

  async function copy(text, message) {
    try {
      await navigator.clipboard.writeText(text);
      toast(message || 'Copied');
    } catch (_) {
      toast('Couldn\u2019t copy. Select the text and copy it yourself.');
    }
  }

  const ICON = {
    home: '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M2.5 7.5 8.5 2.5l6 5v6.25a.75.75 0 0 1-.75.75H10.5v-4h-4v4H3.25a.75.75 0 0 1-.75-.75z"/></svg>',
    notes: '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="3" y="2" width="11" height="13" rx="2"/><path d="M5.75 6h5.5M5.75 8.5h5.5M5.75 11h3"/></svg>',
    analytics: '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="6" cy="10" r="3.5"/><circle cx="11.5" cy="5.5" r="2.5"/><circle cx="12" cy="12.25" r="1.75"/></svg>',
    connect: '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M6.5 10.5 10.5 6.5M5.5 8 3.75 9.75a2.47 2.47 0 0 0 3.5 3.5L9 11.5M8 5.5l1.75-1.75a2.47 2.47 0 0 1 3.5 3.5L11.5 9"/></svg>',
    search: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="#66645C" stroke-width="1.6" aria-hidden="true"><circle cx="7" cy="7" r="4.75"/><path d="m10.5 10.5 3 3"/></svg>',
    arrow: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3 7h8M7.5 3.5 11 7l-3.5 3.5"/></svg>',
    chevron: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="m4.5 6.25 3.5 3.5 3.5-3.5"/></svg>',
    check: '<svg width="11" height="11" viewBox="0 0 11 11" fill="none" stroke="#1A1A1A" stroke-width="2" aria-hidden="true"><path d="m2 5.75 2.25 2.25L9 3"/></svg>',
    copy: '<svg width="13" height="13" viewBox="0 0 13 13" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><rect x="4" y="4" width="7.5" height="7.5" rx="1.5"/><path d="M8.5 4V2.75A1.25 1.25 0 0 0 7.25 1.5h-4.5A1.25 1.25 0 0 0 1.5 2.75v4.5A1.25 1.25 0 0 0 2.75 8.5H4"/></svg>',
  };
  const LOGO = '<svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><rect width="26" height="26" rx="8" fill="#1A1A1A"/><circle cx="10.5" cy="13" r="4" fill="none" stroke="#FAF8EF" stroke-width="2"/><circle cx="18" cy="13" r="2" fill="#FAF8EF"/></svg>';

  // --- Markdown, escaped first -----------------------------------------------------------------

  // One pass over the raw text finds code, links, bare URLs and ps: citations. Each piece is escaped on its own,
  // and bold and italics apply only to the plain text between them, so no rule can reach into HTML another made.
  const TOKEN = /`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^)\s"<>]+)\)|(?<![^\s(])(https?:\/\/[^\s<>")]+)|\bps:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/g;
  const link = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  const emphasis = (escaped) => escaped
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[\s(])\*([^*\s][^*\n]*?)\*(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>');

  function inline(text) {
    let out = '', last = 0;
    for (const m of text.matchAll(TOKEN)) {
      out += emphasis(esc(text.slice(last, m.index)));
      if (m[1] !== undefined) out += `<code>${esc(m[1])}</code>`;
      else if (m[2] !== undefined) out += link(m[3], emphasis(esc(m[2])));
      else if (m[4] !== undefined) out += link(m[4], esc(m[4]));
      else out += `<a href="/notes/${m[5]}" data-link>ps:${m[5]}</a>`;
      last = m.index + m[0].length;
    }
    return out + emphasis(esc(text.slice(last)));
  }

  function markdown(source) {
    const lines = String(source || '').replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    const startsBlock = (line) => /^(```|#{1,4}\s|\s*[-*+]\s+|\s*\d+[.)]\s+|>)/.test(line);
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^```/.test(line)) {
        const code = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
        i++;
        out.push(`<pre><code>${esc(code.join('\n'))}</code></pre>`);
      } else if (/^#{1,4}\s/.test(line)) {
        const level = line.match(/^#+/)[0].length;
        out.push(`<h${level}>${inline(line.replace(/^#+\s*/, ''))}</h${level}>`);
        i++;
      } else if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+[.)]\s+/.test(line)) {
        const ordered = /^\s*\d/.test(line);
        const items = [];
        while (i < lines.length && (ordered ? /^\s*\d+[.)]\s+/ : /^\s*[-*+]\s+/).test(lines[i])) {
          items.push(`<li>${inline(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''))}</li>`);
          i++;
        }
        out.push(ordered ? `<ol>${items.join('')}</ol>` : `<ul>${items.join('')}</ul>`);
      } else if (/^>/.test(line)) {
        const quote = [];
        while (i < lines.length && /^>/.test(lines[i])) quote.push(lines[i++].replace(/^>\s?/, ''));
        out.push(`<blockquote>${inline(quote.join('\n')).replace(/\n/g, '<br>')}</blockquote>`);
      } else if (!line.trim()) {
        i++;
      } else {
        const para = [];
        while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) para.push(lines[i++]);
        out.push(`<p>${inline(para.join('\n')).replace(/\n/g, '<br>')}</p>`);
      }
    }
    return out.join('');
  }

  // --- Sidebar ---------------------------------------------------------------------------------

  async function renderSide(path) {
    const current = (route) => (route === '/' ? path === '/' : path.startsWith(route)) ? ' aria-current="page"' : '';
    let notes = '', running = '<span class="dot"></span>Running on ' + esc(location.host);
    try {
      const status = await api('/api/status');
      notes = `<span class="count">${int(status.notes)}</span>`;
    } catch (_) {
      running = '<span class="dot off"></span>Can\u2019t reach Priorset';
    }
    side.innerHTML = `
      <a class="brand" href="/" data-link>${LOGO}<span>Priorset</span></a>
      <nav class="nav" aria-label="Main">
        <a href="/" data-link${current('/')}>${ICON.home}Home</a>
        <a href="/notes" data-link${current('/notes')}>${ICON.notes}Notes${notes}</a>
        <a href="/analytics" data-link${current('/analytics')}>${ICON.analytics}Analytics</a>
        <a href="/connect" data-link${current('/connect')}>${ICON.connect}Connect tools</a>
      </nav>
      <div class="grow"></div>
      <div class="teams">
        <strong>Priorset for Teams</strong>
        <p>Share what your agents learn with your team. You approve every note.</p>
        <a href="https://priorset.dev/teams/" target="_blank" rel="noopener noreferrer">Join the waitlist</a>
      </div>
      <div class="running">${running}</div>`;
  }

  // --- Shared pieces ---------------------------------------------------------------------------

  const tagClass = (groups, tag) => 't' + (groups && tag in groups ? groups[tag] : 3);
  const tagLink = (groups, tag) => `<a class="tag ${tagClass(groups, tag)}" href="/notes?tag=${encodeURIComponent(tag)}" data-link>#${esc(tag)}</a>`;

  function noteRow(note, groups) {
    return `
      <a class="note-row" href="/notes/${esc(note.id)}" data-link>
        <div class="body">
          <div class="meta"><span class="title">${esc(note.title)}</span>${note.versions > 1 ? '<span class="outline">Corrected</span>' : ''}</div>
          ${note.summary ? `<span class="sum">${esc(note.summary)}</span>` : ''}
          <div class="meta">${note.tags.map((t) => `<span class="tag ${tagClass(groups, t)}">#${esc(t)}</span>`).join('')}<span class="when">${esc(note.tool)} · ${esc(when(note.created_at))}</span></div>
        </div>
        <div class="count"><b>${int(note.found)}</b><span>times matched</span></div>
      </a>`;
  }

  const searchBox = (id, value, placeholder) => `
    <form class="search" role="search" data-form="search">
      ${ICON.search}
      <label for="${id}" class="sr">${esc(placeholder)}</label>
      <input id="${id}" name="q" type="search" autocomplete="off" placeholder="${esc(placeholder)}" value="${esc(value || '')}">
      <span class="kbd" aria-hidden="true">${/Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'}</span>
    </form>`;

  function errorBox(error) {
    return `<div class="wrap"><div class="error-box"><strong>Couldn\u2019t load this page.</strong> ${esc(error.message)}</div></div>`;
  }

  // --- Home ------------------------------------------------------------------------------------

  async function homeView(id) {
    const data = await api('/api/home');
    if (id !== state.renderId) return;
    const hour = new Date().getHours();
    const hello = hour < 5 ? 'Working late,' : hour < 12 ? 'Good morning,' : hour < 18 ? 'Good afternoon,' : 'Good evening,';
    const second = data.notes === 0 ? 'save your first note to get started.'
      : data.found_week > 0 ? `${plural(data.found_week, 'search', 'searches')} matched a note this week.`
      : 'no search has matched a note this week.';
    const diff = data.found_week - data.found_last_week;
    const badge = data.found_last_week === 0 && data.found_week === 0 ? '' : `<span class="badge">${diff > 0 ? '+' + int(diff) : diff < 0 ? '\u2212' + int(-diff) : 'Same as'} ${diff === 0 ? 'last week' : 'on last week'}</span>`;
    const maxDay = Math.max(1, ...data.week.map((d) => d.found));
    const bars = data.week.map((d, i) => `<div><i class="${i === data.week.length - 1 ? 'today' : ''}" style="height:${Math.round(d.found / maxDay * 40) + 2}px" title="${esc(DAYS[localDate(d.date).getDay()])}: ${int(d.found)}"></i><b>${DAYS[localDate(d.date).getDay()][0]}</b></div>`).join('');
    const dotsShown = Math.min(data.notes, 48);
    const fresh = Math.min(data.saved_week, dotsShown);
    const dots = Array.from({ length: dotsShown }, (_, i) => `<i class="${i >= dotsShown - fresh ? 'new' : ''}"></i>`).join('');
    const rate = data.searches_90 ? Math.round(data.found_90 / data.searches_90 * 100) : null;
    const ring = 2 * Math.PI * 30;
    const groups = data.tag_groups;
    const maxTopic = Math.max(1, ...data.topics.map((t) => t.found));

    main.innerHTML = `
      <div class="wrap">
        <div class="topbar">
          <span class="muted">${esc(new Date().toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' }))}</span>
          ${searchBox('home-search', '', 'Search your notes')}
        </div>
        <h1 class="h1">${hello}<br><span class="second">${esc(second)}</span></h1>
        <div class="grid4">
          <div class="tile">
            <span class="label">Searches with a match, this week</span>
            <div class="row-wrap" style="gap:10px;align-items:baseline"><span class="num">${int(data.found_week)}</span>${badge}</div>
            <div class="bars" role="img" aria-label="Searches that matched a note, last 7 days: ${data.week.map((d) => d.found).join(', ')}">${bars}</div>
          </div>
          <div class="tile">
            <span class="label">Notes saved</span>
            <div class="row-wrap" style="gap:10px;align-items:baseline"><span class="num">${int(data.notes)}</span><span class="muted">${int(data.saved_week)} this week</span></div>
            ${dotsShown ? `<div class="dots" role="img" aria-label="${plural(data.notes, 'note')}, ${int(data.saved_week)} saved this week">${dots}</div>` : '<span class="foot">Agents are told to save a note only when you agree.</span>'}
            ${data.notes > 48 ? `<span class="foot">The newest 48 shown</span>` : ''}
          </div>
          <div class="tile">
            <span class="label">Searches with a match</span>
            <div class="row-wrap" style="gap:12px;align-items:center;justify-content:space-between">
              <span class="num">${rate === null ? '\u2013' : rate + '<span style="font-size:30px">%</span>'}</span>
              <svg width="74" height="74" viewBox="0 0 74 74" role="img" aria-label="${rate === null ? 'No searches yet' : rate + ' percent'}"><circle cx="37" cy="37" r="30" fill="none" stroke="#EFECE0" stroke-width="9"/>${rate ? `<circle cx="37" cy="37" r="30" fill="none" stroke="#1A1A1A" stroke-width="9" stroke-linecap="round" stroke-dasharray="${(ring * rate / 100).toFixed(1)} ${ring.toFixed(1)}" transform="rotate(-90 37 37)"/>` : ''}</svg>
            </div>
            <span class="foot">${data.searches_90 ? `${int(data.found_90)} of ${plural(data.searches_90, 'search', 'searches')} in 90 days returned a note` : 'No searches yet'}</span>
          </div>
          <div class="tile dark">
            <span class="label">Days in a row with a match</span>
            <div class="row-wrap" style="gap:10px;align-items:baseline"><span class="num">${int(data.streak)}</span><span style="font-family:var(--serif);font-size:20px">day streak</span></div>
            <div class="streak">${data.streak_week.map((d) => `<div><span class="${d.on ? 'on' : ''}">${d.on ? ICON.check : ''}</span>${DAYS[localDate(d.date).getDay()][0]}</div>`).join('')}</div>
            <span class="foot muted">Longest: ${plural(data.longest_streak, 'day')}</span>
          </div>
        </div>
        <div class="row-wrap">
          <section class="card" style="flex:1.7 1 520px;min-width:0;padding-bottom:10px">
            <div class="card-head"><h2 class="h2">Recent notes</h2><a href="/notes" data-link class="link">All ${plural(data.notes, 'note')}</a></div>
            ${data.recent.length ? data.recent.map((n) => noteRow(n, groups)).join('') : '<div class="empty"><strong>No notes yet.</strong>When an agent finds a root cause, it will offer to save a note. Connect a tool to start.</div>'}
          </section>
          <div class="stack" style="flex:1 1 300px;min-width:0;gap:20px">
            <section class="card stack">
              <h2 class="h2">What you reach for</h2>
              ${data.topics.length ? `<div class="cloud">${data.topics.map((t) => `<a class="tag ${tagClass(groups, t.tag)}" href="/notes?tag=${encodeURIComponent(t.tag)}" data-link style="font-size:${(12 + (t.found / maxTopic) * 9).toFixed(1)}px">${esc(t.tag)}</a>`).join('')}</div>` : '<p class="muted" style="margin:0">Tags show up here once notes have them.</p>'}
              <a class="pill" href="/analytics" data-link style="align-self:flex-start">Open analytics${ICON.arrow}</a>
            </section>
            <section class="card" style="padding-bottom:8px">
              <h2 class="h2" style="margin-bottom:4px">Lately</h2>
              ${data.feed.length ? data.feed.map(feedItem).join('') : '<p class="empty" style="padding:12px 0">Nothing yet. What your agents do with Priorset shows up here.</p>'}
            </section>
          </div>
        </div>
      </div>`;
  }

  function feedItem(item) {
    let verb, what, cls = '';
    if (item.action === 'search') {
      verb = item.found ? 'searched' : 'searched, no match';
      what = `\u201c${esc(item.query)}\u201d`;
      cls = item.found ? '' : 'miss';
    } else {
      verb = item.action === 'get' ? 'opened' : item.corrected ? 'saved a correction' : 'saved';
      what = item.note.id ? `<a href="/notes/${esc(item.note.id)}" data-link>${esc(item.note.title)}</a>` : esc(item.note.title);
      cls = item.action === 'publish' ? 'saved' : '';
    }
    return `
      <div class="feed-item">
        <span class="mark ${cls}" aria-hidden="true">${esc(mark(item.tool))}</span>
        <div style="min-width:0;display:flex;flex-direction:column;gap:2px">
          <span><b style="font-weight:650">${esc(item.tool)}</b> ${verb}${item.action === 'search' && item.found ? ` · ${plural(item.found, 'note')} matched` : ''}</span>
          <span class="what">${what}</span>
          <span class="muted" style="font-size:12px">${esc(when(item.when))}</span>
        </div>
      </div>`;
  }

  // --- Notes -----------------------------------------------------------------------------------

  async function notesView(id, noteId, params) {
    const q = params.get('q') || '', tag = params.get('tag') || '';
    const query = new URLSearchParams();
    if (q) query.set('q', q);
    if (tag) query.set('tag', tag);
    const list = await api('/api/notes?' + query.toString());
    if (id !== state.renderId) return;
    const selected = noteId || (list.notes[0] && list.notes[0].id);
    let note = null, noteError = null;
    if (selected) {
      try { note = await api('/api/notes/' + encodeURIComponent(selected)); } catch (error) { noteError = error; }
    }
    if (id !== state.renderId) return;
    const groups = list.tag_groups;
    const suffix = query.toString() ? '?' + query.toString() : '';

    main.innerHTML = `
      <div class="wrap">
        <div class="notes-layout">
          <section class="card notes-list" aria-label="Notes">
            ${searchBox('notes-search', q, 'Search your notes')}
            ${tag ? `<div class="filters"><span class="tag ${tagClass(groups, tag)}">#${esc(tag)}</span><a class="link" href="/notes${q ? '?q=' + encodeURIComponent(q) : ''}" data-link>Clear tag</a></div>` : ''}
            <div class="list-count">${plural(list.notes.length, 'NOTE', 'NOTES')}${q || tag ? ' MATCHING' : ''}</div>
            <div id="note-list">${list.notes.map((n) => `
              <a class="list-item" href="/notes/${esc(n.id)}${suffix}" data-link${note && n.id === note.id ? ' aria-current="page"' : ''}>
                <span class="title">${esc(n.title)}</span>
                ${n.summary ? `<span class="sum">${esc(n.summary)}</span>` : ''}
                <span class="when">${esc(n.tool)} · ${esc(when(n.created_at))} · matched ${int(n.found)}×</span>
              </a>`).join('') || `<div class="empty" style="padding:16px 12px">${q || tag ? 'No notes match.' : 'No notes yet.'}</div>`}
            </div>
          </section>
          <section class="card note-detail" aria-label="Note">
            ${note ? noteDetail(note, groups, suffix) : noteError ? `<div class="error-box">${esc(noteError.message)}</div>` : '<div class="empty"><strong>Nothing to show.</strong>Notes your agents save appear here.</div>'}
          </section>
        </div>
      </div>`;
  }

  function noteDetail(note, groups, suffix) {
    const versionCount = note.versions.length;
    const position = note.versions.findIndex((v) => v.current) + 1;
    const usage = note.usage.map((u) => `
      <tr>
        <td>${esc(when(u.when))}</td>
        <td>${esc(u.tool)}</td>
        <td>${u.action === 'search' ? `Searched \u201c${esc(u.query || '')}\u201d, ranked ${int(u.rank)}` : 'Opened it'}${u.older_version ? ' <span class="muted">(older version)</span>' : ''}</td>
      </tr>`).join('');
    return `
      ${note.replaced_by ? `<div class="banner ink" style="margin-bottom:18px"><span>This is an older version. A correction replaced it, and agents no longer find this one.</span><a href="/notes/${esc(note.replaced_by.slice(3))}" data-link>Open the current version</a></div>` : ''}
      <div class="head">
        <button class="cite" type="button" data-action="copy" data-text="${esc(note.cite_as)}" aria-label="Copy the citation ${esc(note.cite_as)}">${esc(note.cite_as.slice(0, 15))}…${ICON.copy}</button>
        <div class="row-wrap" style="gap:8px">
          ${versionCount > 1 ? `<span class="outline" style="align-self:center">Version ${position} of ${versionCount}</span>` : ''}
          <button class="pill small danger" type="button" data-action="ask-delete">Delete</button>
        </div>
      </div>
      ${state.confirmDelete ? `
        <div class="confirm" style="margin-top:14px">
          <span style="flex:1 1 260px">Delete this note${versionCount > 1 ? ` and its ${plural(versionCount - 1, 'other version')}` : ''} for good? Agents won\u2019t find it again.</span>
          <button class="pill small danger ink" type="button" data-action="delete" data-id="${esc(note.id)}" data-back="/notes${esc(suffix)}">Delete for good</button>
          <button class="pill small" type="button" data-action="cancel-delete">Cancel</button>
        </div>` : ''}
      <h1 class="note-title">${esc(note.title)}</h1>
      <div class="facts">
        <span>Saved by <b>${esc(note.tool)}</b></span>
        <span>${esc(when(note.created_at))}</span>
        ${note.repo ? `<span>Repo <b class="mono" style="font-weight:400">${esc(note.repo)}</b></span>` : ''}
        ${note.path ? `<span>File <b class="mono" style="font-weight:400">${esc(note.path)}</b></span>` : ''}
        ${note.url && /^https?:\/\//.test(note.url) ? `<a href="${esc(note.url)}" target="_blank" rel="noopener noreferrer">Source link</a>` : ''}
        <span>Matched <b>${int(note.found)}</b> · opened <b>${int(note.opened)}</b></span>
      </div>
      ${note.tags.length ? `<div class="meta" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:14px">${note.tags.map((t) => tagLink(groups, t)).join('')}</div>` : ''}
      <div class="prose" style="margin-top:22px">${markdown(note.content)}</div>
      ${versionCount > 1 ? `
        <div class="section-label"><span>Versions</span><span>Newest last</span></div>
        <div class="versions">${note.versions.map((v, i) => v.current
          ? `<span class="here"><span>Version ${i + 1} · ${esc(v.title)}</span><span>${esc(v.tool)} · ${esc(when(v.created_at))}</span></span>`
          : `<a href="/notes/${esc(v.id)}" data-link><span>Version ${i + 1} · ${esc(v.title)}</span><span class="muted">${esc(v.tool)} · ${esc(when(v.created_at))}</span></a>`).join('')}
        </div>` : ''}
      <div class="section-label"><span>Matched and opened by your agents</span><span>${plural(note.found, 'search', 'searches')} · ${plural(note.opened, 'open')}</span></div>
      ${usage ? `<div class="scroll-x"><table class="usage"><tbody>${usage}</tbody></table></div>` : '<p class="muted" style="margin:0">No agent search has matched or opened this note yet.</p>'}`;
  }

  // --- Analytics -------------------------------------------------------------------------------

  const GROUP_FILL = ['#DCE7F9', '#FCDCCF', '#D3F0E7', '#ECE9DD'];
  const GROUP_HUE = ['#2F6FD0', '#E8613A', '#0E9F7E', '#A8A496'];
  const HEAT = ['#EFECE0', '#D5D0BF', '#A29E8F', '#5F5C54', '#1A1A1A'];

  function packCircles(items, pad) {
    const placed = [];
    for (const c of items) {
      if (!placed.length) { c.x = 0; c.y = 0; placed.push(c); continue; }
      let best = null;
      const fits = (x, y) => placed.every((p) => Math.hypot(p.x - x, p.y - y) >= p.r + c.r + pad - 1e-6);
      const consider = (x, y) => { if (fits(x, y)) { const d = Math.hypot(x, y); if (!best || d < best.d) best = { x, y, d }; } };
      for (const a of placed) {
        for (let t = 0; t < 360; t += 6) {
          const angle = t * Math.PI / 180, R = a.r + c.r + pad;
          consider(a.x + R * Math.cos(angle), a.y + R * Math.sin(angle));
        }
      }
      for (let i = 0; i < placed.length; i++) {
        for (let j = i + 1; j < placed.length; j++) {
          const a = placed[i], b = placed[j], ra = a.r + c.r + pad, rb = b.r + c.r + pad;
          const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy);
          if (d > ra + rb || d < Math.abs(ra - rb) || d === 0) continue;
          const l = (ra * ra - rb * rb + d * d) / (2 * d), h = Math.sqrt(Math.max(0, ra * ra - l * l));
          const mx = a.x + dx * l / d, my = a.y + dy * l / d;
          consider(mx + h * dy / d, my - h * dx / d);
          consider(mx - h * dy / d, my + h * dx / d);
        }
      }
      c.x = best.x; c.y = best.y;
      placed.push(c);
    }
    return placed;
  }

  function enclose(circles) {
    const minX = Math.min(...circles.map((p) => p.x - p.r)), maxX = Math.max(...circles.map((p) => p.x + p.r));
    const minY = Math.min(...circles.map((p) => p.y - p.r)), maxY = Math.max(...circles.map((p) => p.y + p.r));
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    return { cx, cy, r: Math.max(...circles.map((p) => Math.hypot(p.x - cx, p.y - cy) + p.r)) };
  }

  function topicMap(topics, groupNames, width) {
    const shown = topics.slice(0, 40);
    if (!shown.length) return { svg: '<div class="empty"><strong>No tags yet.</strong>Agents add tags when they save notes. They show up here, grouped by the notes they share.</div>', height: 0 };
    const groups = [0, 1, 2, 3].map((g) => {
      const leaves = shown.filter((t) => t.group === g).map((t) => ({ t, r: 14 * Math.sqrt(t.found + 1) })).sort((a, b) => b.r - a.r);
      if (!leaves.length) return null;
      packCircles(leaves, 3);
      const e = enclose(leaves);
      leaves.forEach((l) => { l.x -= e.cx; l.y -= e.cy; });
      return { g, leaves, r: e.r + 14, total: leaves.reduce((s, l) => s + l.t.found, 0) };
    }).filter(Boolean);
    // Side by side, alternating up and down so they nest.
    const off = groups.length > 1 ? Math.min(...groups.map((g) => g.r)) * 0.42 : 0;
    groups.forEach((grp, i) => {
      grp.cy = i % 2 ? off : -off;
      if (i === 0) { grp.cx = grp.r; return; }
      const prev = groups[i - 1], dist = prev.r + grp.r + 12, dy = Math.abs(grp.cy - prev.cy);
      grp.cx = prev.cx + Math.sqrt(Math.max(dist * dist - dy * dy, 0));
      if (i >= 2) { // keep clear of the one before last, on the same row
        const two = groups[i - 2];
        grp.cx = Math.max(grp.cx, two.cx + two.r + grp.r + 12);
      }
    });
    const minX = Math.min(...groups.map((g) => g.cx - g.r)), maxX = Math.max(...groups.map((g) => g.cx + g.r));
    const minY = Math.min(...groups.map((g) => g.cy - g.r)), maxY = Math.max(...groups.map((g) => g.cy + g.r));
    const labelSpace = 30;
    const scale = Math.min(width / (maxX - minX), 480 / (maxY - minY), 1.6);
    const height = (maxY - minY) * scale + labelSpace * 2;
    const ox = (width - (maxX - minX) * scale) / 2 - minX * scale, oy = labelSpace - minY * scale;
    let svg = `<svg class="chart" id="topic-map" viewBox="0 0 ${width} ${height.toFixed(0)}" height="${height.toFixed(0)}" role="group" aria-label="Topic map: tags grouped by the notes they share. Bigger circles were matched more often. Full figures in the By topic table.">`;
    groups.forEach((grp, i) => {
      const cx = ox + grp.cx * scale, cy = oy + grp.cy * scale, r = grp.r * scale;
      svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${GROUP_HUE[grp.g]}" fill-opacity="0.04" stroke="${GROUP_HUE[grp.g]}" stroke-width="1.5" stroke-dasharray="5 4"/>`;
      const above = i % 2 === 0 || groups.length === 1;
      const ly = above ? cy - r - 10 : cy + r + 22;
      svg += `<text x="${cx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" font-family="Newsreader, Georgia, serif" font-size="18" fill="#1A1A1A">${esc(groupNames[grp.g])} <tspan font-family="Fragment Mono, monospace" font-size="11.5" fill="#66645C">${plural(grp.total, 'find')}</tspan></text>`;
      for (const leaf of grp.leaves) {
        const x = cx + leaf.x * scale, y = cy + leaf.y * scale, lr = leaf.r * scale;
        // The largest size that fits the circle; a long tag shrinks before it is dropped.
        const fs = [lr > 50 ? 14 : lr > 35 ? 12.5 : 11, 11, 10, 9].find((size) => leaf.t.tag.length * size * 0.58 < lr * 2 - 8);
        const fitsLabel = fs !== undefined;
        const showCount = fitsLabel && lr >= 34;
        svg += `<g class="bubble" tabindex="0" role="img" data-hover="bubble" data-tag="${esc(leaf.t.tag)}" aria-label="${esc(leaf.t.tag)}: ${plural(leaf.t.notes, 'note')}, matched ${plural(leaf.t.found, 'time')}">
          <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${lr.toFixed(1)}" fill="${GROUP_FILL[grp.g]}" stroke="${GROUP_HUE[grp.g]}"/>
          ${fitsLabel ? `<text x="${x.toFixed(1)}" y="${(y + (showCount ? -4 : 4)).toFixed(1)}" text-anchor="middle" font-size="${fs}" font-weight="600" fill="#1A1A1A">${esc(leaf.t.tag)}</text>` : ''}
          ${showCount ? `<text x="${x.toFixed(1)}" y="${(y + 18).toFixed(1)}" text-anchor="middle" font-family="Newsreader, Georgia, serif" font-size="${lr > 50 ? 24 : 19}" fill="#1A1A1A">${int(leaf.t.found)}</text>` : ''}
        </g>`;
      }
    });
    return { svg: svg + '</svg>', height };
  }

  function sankey(flows) {
    const total = flows.reduce((s, f) => s + f.opens, 0);
    if (!total) return '<div class="empty"><strong>No notes opened yet.</strong>When an agent opens a note, this shows which tool saved it and which tool used it.</div>';
    const sum = (key, name) => flows.filter((f) => f[key] === name).reduce((s, f) => s + f.opens, 0);
    const names = (key) => [...new Set(flows.map((f) => f[key]))].sort((a, b) => sum(key, b) - sum(key, a));
    const src = names('from'), dst = names('to');
    const gap = Math.min(14, 120 / Math.max(1, Math.max(src.length, dst.length) - 1));
    const avail = 280, scale = (avail - gap * (Math.max(src.length, dst.length) - 1)) / total;
    const column = (list, key) => {
      const height = total * scale + gap * (list.length - 1);
      let y = 10 + (avail - height) / 2;
      return list.map((name) => { const h = sum(key, name) * scale; const node = { name, y, h, n: sum(key, name) }; y += h + gap; return node; });
    };
    const left = column(src, 'from'), right = column(dst, 'to');
    const sOff = left.map((n) => n.y), tOff = right.map((n) => n.y);
    let paths = '';
    src.forEach((from, i) => dst.forEach((to, j) => {
      const flow = flows.find((f) => f.from === from && f.to === to);
      if (!flow) return;
      const w = flow.opens * scale, y0 = sOff[i], y1 = tOff[j];
      sOff[i] += w; tOff[j] += w;
      const cross = from !== to;
      paths += `<path class="ribbon" data-hover="flow" data-text="${esc(from)} \u2192 ${esc(to)}: ${plural(flow.opens, 'open')}" d="M140 ${y0.toFixed(1)} C300 ${y0.toFixed(1)} 300 ${y1.toFixed(1)} 460 ${y1.toFixed(1)} L460 ${(y1 + w).toFixed(1)} C300 ${(y1 + w).toFixed(1)} 300 ${(y0 + w).toFixed(1)} 140 ${(y0 + w).toFixed(1)} Z" fill="${cross ? '#1A1A1A' : '#CFCBBB'}" fill-opacity="${cross ? 0.42 : 0.8}" data-base="${cross ? 0.42 : 0.8}"/>`;
    }));
    const label = (n, x, anchor) => `<text x="${x}" y="${(n.y + n.h / 2 + 4.5).toFixed(1)}" text-anchor="${anchor}" font-size="13" font-weight="600" fill="#1A1A1A">${esc(n.name)} <tspan font-family="Fragment Mono, monospace" font-weight="400" font-size="11.5" fill="#66645C">${int(n.n)}</tspan></text>`;
    const nodes = left.map((n) => `<rect x="130" y="${n.y.toFixed(1)}" width="10" height="${Math.max(n.h, 2).toFixed(1)}" rx="3" fill="#1A1A1A"/>${label(n, 122, 'end')}`).join('')
      + right.map((n) => `<rect x="460" y="${n.y.toFixed(1)}" width="10" height="${Math.max(n.h, 2).toFixed(1)}" rx="3" fill="#1A1A1A"/>${label(n, 478, 'start')}`).join('');
    return `<svg class="chart" viewBox="0 0 600 300" role="img" aria-label="Notes opened, by the tool that saved them and the tool that opened them. Full figures in the By tool table.">${paths}${nodes}</svg>`;
  }

  function hourClock(hours) {
    const max = Math.max(...hours);
    if (!max) return '<div class="empty"><strong>No searches yet.</strong>This shows the hours your agents search, in your time zone.</div>';
    const pt = (r, a) => { const t = a * Math.PI / 180; return `${(170 + r * Math.cos(t)).toFixed(1)} ${(170 + r * Math.sin(t)).toFixed(1)}`; };
    const peak = hours.indexOf(max);
    const bars = hours.map((v, h) => {
      const a0 = -90 + h * 15 + 2, a1 = a0 + 11, r0 = 58, r1 = 58 + Math.max(v / max * 82, v ? 3 : 1.5);
      return `<path class="hourbar" data-hover="hour" data-hour="${h}" data-value="${v}" fill="${h === peak ? '#1A1A1A' : '#B9B5A6'}" d="M${pt(r0, a0)} L${pt(r1, a0)} A${r1.toFixed(1)} ${r1.toFixed(1)} 0 0 1 ${pt(r1, a1)} L${pt(r0, a1)} A58 58 0 0 0 ${pt(r0, a0)} Z"/>`;
    }).join('');
    return `<svg class="chart" viewBox="0 0 340 340" style="max-width:360px;margin:0 auto" role="img" aria-label="Searches by hour of day. Busiest at ${hourName(peak)}, with ${int(max)}.">
      <circle cx="170" cy="170" r="58" fill="none" stroke="#E6E2D3"/>
      <circle cx="170" cy="170" r="140" fill="none" stroke="#F0EDE2" stroke-dasharray="2 4"/>
      ${bars}
      <g font-family="Fragment Mono, monospace" font-size="10.5" fill="#66645C">
        <text x="170" y="12" text-anchor="middle">12 AM</text><text x="334" y="174" text-anchor="end">6 AM</text>
        <text x="170" y="336" text-anchor="middle">12 PM</text><text x="6" y="174">6 PM</text>
      </g>
      <text id="clock-num" x="170" y="172" text-anchor="middle" font-family="Newsreader, Georgia, serif" font-size="40" fill="#1A1A1A">${int(max)}</text>
      <text id="clock-label" x="170" y="193" text-anchor="middle" font-size="11" fill="#66645C">searches at ${hourName(peak)}</text>
    </svg>`;
  }

  function calendar(cal) {
    const start = localDate(cal.start);
    const total = 91, cell = 22, step = 26, left = 32, top = 18;
    let svg = `<svg class="chart" viewBox="0 0 ${left + 13 * step} ${top + 7 * step}" style="max-width:${left + 13 * step}px" role="img" aria-label="Days in the last 13 weeks when a search matched a note.">`;
    ['Mon', 'Wed', 'Fri'].forEach((d, i) => { svg += `<text x="0" y="${top + (1 + i * 2) * step + 15}" font-family="Fragment Mono, monospace" font-size="10" fill="#66645C">${d}</text>`; });
    const max = Math.max(1, ...cal.days);
    for (let i = 0; i < total; i++) {
      const date = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
      const col = Math.floor(i / 7), row = i % 7, x = left + col * step, y = top + row * step;
      if (row === 0 && (col === 0 || date.getDate() <= 7)) svg += `<text x="${x}" y="11" font-family="Fragment Mono, monospace" font-size="10" fill="#66645C">${MONTHS[date.getMonth()]}</text>`;
      if (i >= cal.days.length) { svg += `<rect x="${x + 0.5}" y="${y + 0.5}" width="${cell - 1}" height="${cell - 1}" rx="6" fill="none" stroke="#D5D0BF" stroke-dasharray="3 3"/>`; continue; }
      const v = cal.days[i], level = v === 0 ? 0 : Math.min(4, Math.ceil(v / max * 4));
      svg += `<rect class="cell" data-hover="day" data-text="${esc(DAYS[date.getDay()] + ', ' + shortDate(date))} · ${v === 1 ? '1 search matched a note' : int(v) + ' searches matched a note'}" x="${x}" y="${y}" width="${cell}" height="${cell}" rx="6" fill="${HEAT[level]}"/>`;
    }
    return svg + '</svg>';
  }

  function groupNamesOf(topics) {
    return [0, 1, 2].map((g) => {
      const tags = topics.filter((t) => t.group === g).map((t) => t.tag);
      return tags.length ? tags.slice(0, 2).join(' & ') : '';
    }).concat(['Other']);
  }

  async function analyticsView(id) {
    const data = await api('/api/analytics?days=' + state.range);
    if (id !== state.renderId) return;
    const t = data.totals;
    const names = groupNamesOf(data.topics);
    const used = [...new Set(data.topics.slice(0, 40).map((x) => x.group))].sort();
    const width = Math.max(320, Math.min(1128, (main.clientWidth || 1200) - 88) - 58);
    const map = topicMap(data.topics, names, width);
    const top = data.topics[0];
    const crossPct = t.opened ? Math.round(t.cross_tool_opens / t.opened * 100) : 0;
    const peak = data.hours.indexOf(Math.max(...data.hours));
    const word = data.words[0];
    const activeDays = data.calendar.days.filter((v) => v > 0).length;
    const since = localDate(data.since), today = localDate(data.today);
    const maxWord = Math.max(1, ...data.words.map((w) => w.searches)), minWord = Math.min(...data.words.map((w) => w.searches), maxWord);
    const groups = data.tag_groups;
    hover.topics = data.topics;
    hover.names = names;
    const rangeLabel = { 7: '7 days', 30: '30 days', 90: '90 days', 365: '1 year' };

    main.innerHTML = `
      <div class="wrap" style="gap:22px">
        <div class="row-wrap" style="justify-content:space-between;align-items:flex-end;margin-bottom:8px">
          <div class="stack" style="gap:12px">
            <span class="eyebrow">Last ${rangeLabel[data.days]} · ${shortDate(since)} \u2013 ${shortDate(today)}</span>
            <h1 class="h1">What your agents<br><span class="second">keep coming back to.</span></h1>
            <p class="lede">Drawn from your own usage log. Hover any shape for its numbers. The full figures are at the bottom.</p>
          </div>
          <div class="range" role="group" aria-label="Time range">${[7, 30, 90, 365].map((d) => `<button type="button" data-action="range" data-days="${d}" aria-pressed="${d === data.days}">${rangeLabel[d]}</button>`).join('')}</div>
        </div>

        <section class="card stack" style="padding:28px 28px 24px;gap:18px">
          <div class="row-wrap" style="justify-content:space-between">
            <div class="stack" style="flex:1 1 420px;gap:6px">
              <span class="eyebrow">Topic map</span>
              <h2 class="h2">${top && top.found ? `${esc(top.tag)} is the topic you reach for most.` : 'Your topics, by how often searches matched them.'}</h2>
              <span class="muted" style="font-size:13.5px">Each circle is a tag. The bigger it is, the more often searches matched its notes. Tags that share notes sit together. Click one to see its notes.</span>
            </div>
            <div class="readout" id="bubble-readout" aria-live="polite">${top ? bubbleReadout(top, names) : '<span>Nothing to show yet.</span>'}</div>
          </div>
          <div class="scroll-x">${map.svg}</div>
          ${data.topics.length ? `<div class="legend">${used.map((g) => `<span><i class="sw s${g}"></i>${esc(names[g])}</span>`).join('')}<span style="margin-left:auto" class="muted">A note with two tags counts in both circles.</span></div>` : ''}
        </section>

        <div class="row-wrap" style="gap:22px;align-items:stretch">
          <section class="card stack" style="flex:1.3 1 520px;min-width:0;padding:28px">
            <span class="eyebrow">Where notes travel</span>
            <h2 class="h2">${t.opened ? `${crossPct}% of the notes your agents opened were saved by another tool.` : 'Which tool saved a note, and which one used it.'}</h2>
            <div class="row-wrap" style="justify-content:space-between;font-size:12px;font-weight:600;color:var(--muted)"><span>Saved in</span><span id="flow-readout" style="font-size:13px;font-weight:500;color:var(--ink)" aria-live="polite"></span><span>Opened from</span></div>
            ${sankey(data.flows)}
            ${t.opened ? '<div class="legend"><span><i class="sw" style="width:18px;height:8px;border-radius:3px;background:#1A1A1A;opacity:.6"></i>Crossed to another tool</span><span><i class="sw" style="width:18px;height:8px;border-radius:3px;background:#CFCBBB"></i>Same tool</span></div>' : ''}
          </section>
          <section class="card stack" style="flex:1 1 380px;min-width:0;padding:28px">
            <span class="eyebrow">When agents look</span>
            <h2 class="h2">${t.searches ? `Busiest at ${hourName(peak)}.` : 'The hours your agents search.'}</h2>
            ${hourClock(data.hours)}
          </section>
        </div>

        <div class="row-wrap" style="gap:22px;align-items:stretch">
          <section class="card stack" style="flex:1.3 1 520px;min-width:0;padding:28px">
            <span class="eyebrow">What agents search for</span>
            <h2 class="h2">${word ? `\u201c${esc(word.word)}\u201d is the word that keeps coming up.` : 'The words your agents search with.'}</h2>
            <span id="word-readout" style="font-size:13px;color:var(--ink2);min-height:19px" aria-live="polite">${word ? esc(wordText(word)) : ''}</span>
            ${data.words.length ? `<div class="words">${middleOut(data.words).map((w) => {
              const size = 12 + (maxWord === minWord ? 0.5 : (w.searches - minWord) / (maxWord - minWord)) * 22;
              return `<button type="button" class="${tagClass(groups, w.key)}${size >= 24 ? ' serif' : ''}${w === word ? ' on' : ''}" data-hover="word" data-action="word" data-word="${esc(w.word)}" data-text="${esc(wordText(w))}" style="font-size:${size.toFixed(1)}px;padding:${size >= 22 ? '6px 18px' : '4px 12px'}">${esc(w.word)}</button>`;
            }).join('')}</div>` : '<div class="empty">No searches in this range.</div>'}
          </section>
          <section class="card stack" style="flex:1 1 380px;min-width:0;padding:28px">
            <span class="eyebrow">Days with a match · last 13 weeks</span>
            <h2 class="h2">A search matched a note on ${int(activeDays)} of ${int(data.calendar.days.length)} days.</h2>
            <span id="day-readout" style="font-size:13px;color:var(--ink2);min-height:19px" aria-live="polite">Hover a day.</span>
            ${calendar(data.calendar)}
            <div class="scale">Fewer${HEAT.map((c) => `<i style="background:${c}"></i>`).join('')}More searches with a match</div>
          </section>
        </div>

        <div class="stack" style="gap:6px;margin-top:30px">
          <h2 class="h2" style="font-size:44px">The numbers</h2>
          <span class="muted">Everything above, as figures. ${shortDate(since)} \u2013 ${shortDate(today)}. A match means a search returned at least one note, not that the note was right; opened means the agent read it in full.</span>
        </div>
        <div class="grid5">
          ${kpi('Searches', t.searches, `${(t.searches / data.days).toFixed(1)} a day`)}
          ${kpi('Matched a note', t.found, t.searches ? `${Math.round(t.found / t.searches * 100)}% of searches` : 'No searches yet')}
          ${kpi('Notes opened', t.opened, `${int(t.cross_tool_opens)} from another tool`)}
          ${kpi('Notes saved', t.saved, 'each with your OK')}
          ${kpi('Corrected', t.corrected, 'older versions kept')}
        </div>
        <section class="card tight stack" style="gap:8px">
          <h3 class="h3" style="padding:0 14px">By tool</h3>
          <div class="scroll-x"><table class="data">
            <thead><tr><th scope="col" style="width:28%">Tool</th><th scope="col" class="r" style="width:14%">Searches</th><th scope="col" class="r" style="width:16%">Matched a note</th><th scope="col" class="r" style="width:13%">Hit rate</th><th scope="col" class="r" style="width:15%">Notes opened</th><th scope="col" class="r" style="width:14%">Notes saved</th></tr></thead>
            <tbody>${data.by_tool.map((r) => `<tr><th scope="row">${esc(r.tool)}</th><td class="r">${int(r.searches)}</td><td class="r">${int(r.found)}</td><td class="r">${r.searches ? Math.round(r.found / r.searches * 100) + '%' : '\u2013'}</td><td class="r">${int(r.opened)}</td><td class="r">${int(r.saved)}</td></tr>`).join('') || '<tr><td colspan="6" class="muted">No agent activity in this range.</td></tr>'}</tbody>
            ${data.by_tool.length > 1 ? `<tfoot><tr><th scope="row">Total</th><td class="r">${int(t.searches)}</td><td class="r">${int(t.found)}</td><td class="r">${t.searches ? Math.round(t.found / t.searches * 100) + '%' : '\u2013'}</td><td class="r">${int(t.opened)}</td><td class="r">${int(t.saved)}</td></tr></tfoot>` : ''}
          </table></div>
        </section>
        <section class="card tight stack" style="gap:8px">
          <div class="card-head" style="padding:0 14px"><h3 class="h3">By topic</h3><span class="muted" style="font-size:12.5px">Most matched first. A note with two tags counts toward both.</span></div>
          <div class="scroll-x"><table class="data">
            <thead><tr><th scope="col" style="width:26%">Topic</th><th scope="col" style="width:22%">Group</th><th scope="col" class="r" style="width:11%">Notes</th><th scope="col" class="r" style="width:14%">Times matched</th><th scope="col" class="r" style="width:12%">Per note</th><th scope="col" class="r" style="width:15%">Last matched</th></tr></thead>
            <tbody>${data.topics.slice(0, 100).map((r) => `<tr><th scope="row"><a href="/notes?tag=${encodeURIComponent(r.tag)}" data-link>${esc(r.tag)}</a></th><td><span style="display:inline-flex;align-items:center;gap:7px"><i class="sw s${r.group}" style="width:8px;height:8px"></i>${esc(names[r.group])}</span></td><td class="r">${int(r.notes)}</td><td class="r">${int(r.found)}</td><td class="r">${(r.found / r.notes).toFixed(1)}</td><td class="r">${r.last_found ? esc(when(r.last_found)) : '\u2013'}</td></tr>`).join('') || '<tr><td colspan="6" class="muted">No tags yet.</td></tr>'}</tbody>
          </table></div>
        </section>
      </div>`;
  }

  const kpi = (label, value, foot) => `<div class="tile kpi"><span class="label">${esc(label)}</span><span class="num">${int(value)}</span><span class="foot">${esc(foot)}</span></div>`;
  const wordText = (w) => `\u201c${w.word}\u201d · in ${plural(w.searches, 'search', 'searches')} · ${int(w.found)} matched a note. Click to search your notes for it.`;
  function bubbleReadout(topic, names) {
    return `<span class="big"><i class="sw s${topic.group}"></i>${esc(topic.tag)}</span>
      <span>${plural(topic.notes, 'note')} · matched ${plural(topic.found, 'time')}</span>
      <span>${(topic.found / topic.notes).toFixed(1)} matches per note · ${esc(names[topic.group])}</span>`;
  }
  function middleOut(list) {
    const left = [], right = [];
    list.forEach((item, i) => (i % 2 ? left.unshift(item) : right.push(item)));
    return left.concat(right);
  }

  // --- Connect tools ---------------------------------------------------------------------------

  const TOOL_ORDER = ['claude-code', 'codex', 'cursor', 'vscode'];
  const WHERE = {
    'claude-code': 'Run this in your terminal:',
    codex: 'Add this to ~/.codex/config.toml:',
    cursor: 'Cursor is now Grok Build. Add this to ~/.cursor/mcp.json:',
    vscode: 'For GitHub Copilot in VS Code or the Copilot CLI, add this to ~/.copilot/mcp-config.json:',
  };
  function setupText(label, url, token) {
    switch (label) {
      case 'claude-code': return `claude mcp add --transport http ps ${url} --header "Authorization: Bearer ${token}"`;
      case 'codex': return `[mcp_servers.ps]\nurl = "${url}"\nhttp_headers = { Authorization = "Bearer ${token}" }`;
      case 'cursor': return `{\n  "mcpServers": {\n    "ps": {\n      "url": "${url}",\n      "headers": { "Authorization": "Bearer ${token}" }\n    }\n  }\n}`;
      case 'vscode': return `{\n  "mcpServers": {\n    "ps": {\n      "type": "http",\n      "url": "${url}",\n      "headers": { "Authorization": "Bearer ${token}" },\n      "tools": ["*"]\n    }\n  }\n}`;
      default: return `URL:    ${url}\nHeader: Authorization: Bearer ${token}`;
    }
  }

  async function connectView(id) {
    const data = await api('/api/tools');
    if (id !== state.renderId) return;
    const labels = TOOL_ORDER.concat([...new Set(data.tokens.map((t) => t.label))].filter((l) => !TOOL_ORDER.includes(l)));
    if (state.openTool === null) state.openTool = labels.find((l) => !data.tokens.some((t) => t.label === l)) || '';
    const rows = labels.map((label) => {
      const tokens = data.tokens.filter((t) => t.label === label);
      const name = data.known[label] || label;
      const lastUsed = tokens.map((t) => t.last_used_at).filter(Boolean).sort().pop();
      const status = tokens.length ? (lastUsed ? 'Used ' + when(lastUsed) : 'Connected · not used yet') : 'Not connected';
      const open = state.openTool === label;
      const made = state.created && state.created.label === label ? state.created : null;
      return `
        <div class="tool">
          <button class="tool-head" type="button" data-action="toggle-tool" data-label="${esc(label)}" aria-expanded="${open}">
            <span class="name">${esc(name)}</span>
            <span class="state${tokens.length ? ' on' : ''}"><span class="dot"${tokens.length ? '' : ' style="background:transparent;border:1.5px solid #B9B5A6"'}></span>${esc(status)}</span>
            ${ICON.chevron}
          </button>
          ${open ? `<div class="tool-body">
            ${tokens.map((t) => `<div class="token-line"><span>Token made ${esc(when(t.created_at))}${t.last_used_at ? ' · last used ' + esc(when(t.last_used_at)) : ' · not used yet'}</span><button class="pill small" type="button" data-action="revoke" data-id="${esc(t.id)}">Revoke</button></div>`).join('')}
            ${made ? setupBlock(made, label) : `<div class="row-wrap" style="justify-content:space-between;align-items:center;gap:12px"><span>${tokens.length ? 'Using it somewhere else too? Make a separate token, so you can revoke each one on its own.' : `Make a token for ${esc(name)}, then paste one setup line.`}</span><button class="pill ink small" type="button" data-action="create" data-label="${esc(label)}">${tokens.length ? 'Make another token' : 'Create token'}</button></div>`}
          </div>` : ''}
        </div>`;
    }).join('');
    const custom = state.created && !labels.includes(state.created.label) ? state.created : null;

    main.innerHTML = `
      <div class="wrap" style="max-width:860px">
        <div class="stack" style="gap:8px">
          <h1 class="h1">Connect tools</h1>
          <p class="lede">Every connected tool reads and saves the same notes. Each gets its own token, so you can see which tool did what, and revoke one without touching the others. Stuck? See the <a href="https://priorset.dev/docs/connect/" target="_blank" rel="noopener noreferrer">setup guide</a>, and add <a href="https://priorset.dev/skills/" target="_blank" rel="noopener noreferrer">skills</a> that teach your agents to use Priorset well.</p>
        </div>
        <section class="card server">
          <div class="stack" style="gap:4px;flex:1 1 280px">
            <span style="display:flex;align-items:center;gap:8px;font-family:var(--serif);font-size:22px"><span class="dot"></span>Priorset is running</span>
            <span class="muted">Your tools connect to this address. Only this computer can reach it.</span>
          </div>
          <code>${esc(data.url)}</code>
        </section>
        <section class="card" style="padding-top:6px;padding-bottom:6px">${rows}</section>
        <section class="card stack">
          <h2 class="h3">Another tool</h2>
          <p class="muted" style="margin:0">Any tool that supports MCP over HTTP with a header works. Name it so you can tell it apart.</p>
          ${custom ? setupBlock(custom, custom.label) : `<form class="custom" data-form="custom-token"><label class="sr" for="custom-label">Tool name</label><input id="custom-label" name="label" placeholder="e.g. windsurf" maxlength="40" required><button class="pill ink small" type="submit">Create token</button></form>`}
        </section>
      </div>`;
  }

  function setupBlock(made, label) {
    const text = setupText(label, made.url, made.token);
    return `
      <span>${esc(WHERE[label] || 'Use these settings:')}</span>
      <div class="setup"><pre>${esc(text)}</pre><button class="pill small" type="button" data-action="copy" data-text="${esc(text)}">Copy</button></div>
      <div class="row-wrap" style="justify-content:space-between;align-items:center;gap:10px">
        <span class="once">SHOWN ONCE · PRIORSET KEEPS ONLY A HASH OF THE TOKEN</span>
        <button class="pill small" type="button" data-action="done-token">Done</button>
      </div>`;
  }

  // --- Router ----------------------------------------------------------------------------------

  async function render() {
    const id = ++state.renderId;
    const url = new URL(location.href);
    const path = url.pathname.replace(/\/+$/, '') || '/';
    renderSide(path);
    let view;
    const noteMatch = path.match(/^\/notes\/([^/]+)$/);
    if (path === '/') view = () => homeView(id);
    else if (path === '/notes' || noteMatch) view = () => notesView(id, noteMatch && decodeURIComponent(noteMatch[1]), url.searchParams);
    else if (path === '/analytics') view = () => analyticsView(id);
    else if (path === '/connect') view = () => connectView(id);
    else view = async () => { main.innerHTML = '<div class="wrap"><div class="empty"><strong>There\u2019s no page here.</strong><a href="/" data-link>Go home</a></div></div>'; };
    document.title = { '/': 'Priorset', '/analytics': 'Analytics · Priorset', '/connect': 'Connect tools · Priorset' }[path] || 'Notes · Priorset';
    try {
      await view();
    } catch (error) {
      if (id === state.renderId) main.innerHTML = errorBox(error);
    }
  }

  function go(href, { replace = false, keepScroll = false } = {}) {
    if (href !== location.pathname + location.search) {
      history[replace ? 'replaceState' : 'pushState']({}, '', href);
    }
    state.confirmDelete = false;
    if (!keepScroll) window.scrollTo(0, 0);
    render();
  }

  // --- Events ----------------------------------------------------------------------------------

  const actions = {
    copy: (el) => copy(el.dataset.text, el.dataset.text.startsWith('ps:') ? 'Copied ' + el.dataset.text : 'Copied'),
    'ask-delete': () => { state.confirmDelete = true; render(); },
    'cancel-delete': () => { state.confirmDelete = false; render(); },
    delete: async (el) => {
      el.disabled = true;
      try {
        const result = await api('/api/notes/' + encodeURIComponent(el.dataset.id), { method: 'DELETE' });
        toast(result.deleted.length > 1 ? `Deleted the note and ${plural(result.deleted.length - 1, 'other version')}` : 'Note deleted');
        go(el.dataset.back || '/notes', { replace: true });
      } catch (error) {
        el.disabled = false;
        toast(error.message);
      }
    },
    range: (el) => { state.range = Number(el.dataset.days); render(); },
    word: (el) => go('/notes?q=' + encodeURIComponent(el.dataset.word)),
    'toggle-tool': (el) => {
      state.openTool = state.openTool === el.dataset.label ? '' : el.dataset.label;
      render();
    },
    create: async (el) => createToken(el.dataset.label, el),
    'done-token': () => { state.created = null; render(); },
    revoke: async (el) => {
      if (!window.confirm('Revoke this token? The tool using it stops reaching your notes until you give it a new one.')) return;
      try {
        await api(`/api/tokens/${encodeURIComponent(el.dataset.id)}/revoke`, { method: 'POST' });
        toast('Token revoked');
        render();
      } catch (error) {
        toast(error.message);
      }
    },
  };

  async function createToken(label, el) {
    if (el) el.disabled = true;
    try {
      const made = await api('/api/tokens', { method: 'POST', body: JSON.stringify({ label }) });
      state.created = made;
      state.openTool = made.label;
      render();
    } catch (error) {
      if (el) el.disabled = false;
      toast(error.message);
    }
  }

  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-link]');
    if (link && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && event.button === 0) {
      event.preventDefault();
      if (state.created && !link.getAttribute('href').startsWith('/connect')) state.created = null;
      go(link.getAttribute('href'));
      return;
    }
    const action = event.target.closest('[data-action]');
    if (action && actions[action.dataset.action]) {
      event.preventDefault();
      actions[action.dataset.action](action, event);
      return;
    }
    const bubble = event.target.closest('.bubble');
    if (bubble) go('/notes?tag=' + encodeURIComponent(bubble.dataset.tag));
  });

  document.addEventListener('submit', (event) => {
    const form = event.target.closest('[data-form]');
    if (!form) return;
    event.preventDefault();
    if (form.dataset.form === 'search') {
      const q = form.elements.q.value.trim();
      go('/notes' + (q ? '?q=' + encodeURIComponent(q) : ''));
    } else if (form.dataset.form === 'custom-token') {
      createToken(form.elements.label.value, form.querySelector('button'));
    }
  });

  // Searching on the notes page updates the list as you type.
  let typing;
  document.addEventListener('input', (event) => {
    if (event.target.id !== 'notes-search') return;
    clearTimeout(typing);
    typing = setTimeout(() => {
      const params = new URLSearchParams(location.search);
      const q = event.target.value.trim();
      if (q) params.set('q', q); else params.delete('q');
      const qs = params.toString();
      history.replaceState({}, '', '/notes' + (qs ? '?' + qs : ''));
      const caret = event.target.selectionStart;
      render().then(() => {
        const input = document.getElementById('notes-search');
        if (input) { input.focus(); input.setSelectionRange(caret, caret); }
      });
    }, 250);
  });

  function hover(el) {
    switch (el.dataset.hover) {
      case 'bubble': {
        document.querySelectorAll('.bubble.on').forEach((b) => b.classList.remove('on'));
        el.classList.add('on');
        const readout = document.getElementById('bubble-readout');
        const data = hover.topics && hover.topics.find((t) => t.tag === el.dataset.tag);
        if (readout && data) readout.innerHTML = bubbleReadout(data, hover.names);
        break;
      }
      case 'flow':
        document.querySelectorAll('.ribbon').forEach((r) => r.setAttribute('fill-opacity', r === el ? '0.9' : String(Number(r.dataset.base) * 0.55)));
        document.getElementById('flow-readout').textContent = el.dataset.text;
        break;
      case 'hour':
        document.querySelectorAll('.hourbar').forEach((b) => b.setAttribute('fill', b === el ? '#1A1A1A' : '#B9B5A6'));
        document.getElementById('clock-num').textContent = Number(el.dataset.value).toLocaleString();
        document.getElementById('clock-label').textContent = 'searches at ' + hourName(Number(el.dataset.hour));
        break;
      case 'word':
        document.querySelectorAll('.words button.on').forEach((b) => b.classList.remove('on'));
        el.classList.add('on');
        document.getElementById('word-readout').textContent = el.dataset.text;
        break;
      case 'day':
        document.getElementById('day-readout').textContent = el.dataset.text;
        break;
      default:
    }
  }
  document.addEventListener('mouseover', (event) => { const el = event.target.closest('[data-hover]'); if (el) hover(el); });
  document.addEventListener('focusin', (event) => { const el = event.target.closest('[data-hover]'); if (el) hover(el); });
  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      const input = document.querySelector('.search input');
      if (input) input.focus(); else go('/notes');
    } else if (event.key === 'Enter' && event.target.closest && event.target.closest('.bubble')) {
      go('/notes?tag=' + encodeURIComponent(event.target.closest('.bubble').dataset.tag));
    }
  });
  window.addEventListener('popstate', () => { state.confirmDelete = false; render(); });

  render();
})();
