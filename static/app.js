'use strict';
// 질문별 변경 기록 — 보기 창.
// 서버가 질문별로 칠해서 보낸 판(/api/board)을 그리고, 왼쪽 질문과 오른쪽 칠한 곳을 같은 색 선으로 잇는다.
// 파일을 누르면 VS Code로 그 파일을 연다(/api/open, 처음 칠한 줄로). '창에서 보기'를 누르면 목록 자리에 그 파일 전체가
// 칠한 채로 열리고(/api/file), '고치기'로 그 자리에서 고쳐 저장한다(/api/doc·/api/save).
// 기록이 바뀌면 서버가 /api/events로 바로 알려 준다(창이 떠 있는 동안 연결을 열어 둔다).

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const WIN = new URLSearchParams(location.search).get('w') === 'app';
const USER = -2;                       // 창에서 직접 고친 곳 (질문 번호 자리에 들어가는 값, 색은 회색)
const KIND = { add: '새로 넣음', chg: '바꿈', del: '지움', dl: '줄을 지움', new: '새 파일로 만듦' };
const TOUCH = { added: '새 파일', modified: '고침', deleted: '지움' };
const NOTE = {
  secret: '비밀 파일(.env 같은 것)이라 내용은 저장하지 않았습니다. 바뀐 사실만 남깁니다.',
  big: '1MB가 넘는 파일이라 내용은 저장하지 않았습니다. 바뀐 사실만 남깁니다.',
  binary: '글자 파일이 아니라(엑셀·그림 등) 내용은 저장하지 않았습니다. 바뀐 사실만 남깁니다.',
  lost: '예전 대화에서 불러온 파일인데, 고치기 전·후 내용이 대화 기록과 백업에 남지 않아 바뀐 사실만 보입니다.',
};

const S = {
  rev: null, sessions: [], latest: null, sid: null, follow: true, board: null, act: 0, token: '',
  view: 'sessions', runKey: '', importing: false, version: '',
  cards: new Map(), full: new Map(), color: new Map(), qn: new Map(), busy: false, again: false,
  open: null, openEl: null, listY: 0, fmeta: '', ed: null, notice: null,
};

const hm = t => { const d = new Date(t * 1000); return `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`; };
const md = t => { const d = new Date(t * 1000); return `${d.getMonth() + 1}월 ${d.getDate()}일`; };
const cls = q => (q < 0 || !S.color.has(q)) ? 'cg' : 'c' + S.color.get(q);
const qlabel = q => q === -1 ? '질문 밖에서 바뀜' : q === USER ? '창에서 직접 고침' : S.qn.has(q) ? `질문 ${S.qn.get(q)}` : '다른 질문';
const lastQ = f => f.touch.length ? f.touch[f.touch.length - 1].q : f.last;
const dirty = () => !!S.ed && S.ed.text !== S.ed.text0;

function setLive(text, mode = '') {
  const b = $('#live');
  b.textContent = text;
  b.className = 'badge' + (mode ? ' ' + mode : '');
}

// ── 서버에서 읽기 ──
async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

async function post(url, body) {                         // 저장·열기 요청 (열쇠를 함께 보낸다)
  const go = () => fetch(url, {
    method: 'POST', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-PDiff-Token': S.token },
    body: JSON.stringify(body),
  });
  let r = await go();
  if (r.status === 403) {                                // 보기 서버를 다시 켰으면 열쇠가 바뀐다 — 새로 받아 한 번 더
    const st = await getJSON('/api/state');
    S.token = st.token || S.token;
    r = await go();
  }
  return r;
}

async function refresh() {
  if (S.busy) { S.again = true; return; }
  S.busy = true;
  try {
    const st = await getJSON('/api/state');
    if (st.version && S.version && st.version !== S.version && !dirty()) { location.reload(); return; }   // 새 판 서버로 바뀜
    S.version = st.version || S.version;
    S.rev = st.rev;
    S.token = st.token || S.token;
    S.sessions = st.sessions || [];
    S.latest = st.latest;
    S.importing = !!st.importing;
    showErrors(st.errors || []);
    if (st.db) {
      const dir = st.db.replace(/[\\/][^\\/]*$/, '');
      $('#dbdir').textContent = dir;
      $('#dbitem').title = dir;
    }
    if (st.demo) {
      $('#demopath').textContent = st.demo;
      $('#demohint').classList.remove('hidden');
    }
    if (!S.sessions.length) {
      $('#empty').classList.remove('hidden');
      $('#emptyhead').textContent = S.importing ? '예전 대화를 불러오는 중입니다' : '아직 기록된 세션이 없습니다';
      showView('none');
      setLive(S.importing ? '예전 대화를 불러오는 중' : '세션을 기다리는 중');
      return;
    }
    $('#empty').classList.add('hidden');
    // 답을 쓰는 중인 질문이 새로 생기면 그 세션의 질문 목록으로 넘어간다 (고치는 중에는 넘어가지 않는다)
    const run = S.sessions.find(s => s.running);
    const rk = run ? `${run.sid}:${run.count}` : '';
    if (rk && rk !== S.runKey) S.follow = true;
    S.runKey = rk;
    if (run && S.follow && !S.ed) { S.view = 'board'; S.sid = run.sid; }
    if (S.view === 'board' && !S.sessions.some(s => s.sid === S.sid)) S.view = 'sessions';
    if (S.view === 'sessions') {
      if (S.sid) { resetCards(); S.sid = null; S.board = null; }
      renderSessionList();
      return;
    }
    const prev = S.board && S.board.sid;
    if (S.sid !== prev) resetCards();
    S.board = await getJSON('/api/board?sid=' + encodeURIComponent(S.sid));
    render();
  } catch (e) {
    setLive('보기 서버와 연결이 끊겼습니다', 'off');
  } finally {
    S.busy = false;
    if (S.again) { S.again = false; refresh(); }
  }
}

function connect() {
  const es = new EventSource('/api/events' + (WIN ? '?w=app' : ''));
  es.onmessage = e => { if (Number(e.data) !== S.rev) refresh(); };
  es.onerror = () => setLive('보기 서버가 꺼졌습니다 · 세션을 열거나 질문을 보내면 다시 켜집니다', 'off');
}

function showErrors(lines) {
  const p = $('#errors');
  if (!lines.length) { p.classList.add('hidden'); return; }
  const last = lines[lines.length - 1];
  p.textContent = `기록기에서 알림이 있었습니다 (기록 폴더의 hook-errors.log, 위치는 아래 상태줄) — ${last.slice(0, 160)}`;
  p.classList.remove('hidden');
}

// ── 세션 목록 (첫 화면): 질문 카드와 같은 모양. 누르면 그 세션의 질문 목록 ──
function showView(v) {
  $('#slist').classList.toggle('hidden', v !== 'sessions');
  $('#board').classList.toggle('hidden', v !== 'board');
  $('#bhead').classList.toggle('hidden', v !== 'board');
  if (v !== 'board') { $('#impnote').classList.add('hidden'); $('#links').innerHTML = ''; }
}

const folder = p => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || String(p || '');
const sessTime = s => s.started || s.opened || s.last;
const sessColor = sid => { let h = 0; for (const c of String(sid)) h = (h * 31 + c.charCodeAt(0)) >>> 0; return h % 8; };  // 순서가 바뀌어도 같은 색

function sessionTags(s) {
  if (s.running) return '<span class="state run">답 쓰는 중</span>';
  if (!s.count) return '<span class="state">질문 전</span>';
  if (s.imported >= s.count) return '<span class="state imp" title="Claude Code가 이 PC에 남긴 대화 기록에서 불러온 세션입니다">예전 대화</span>';
  if (s.imported) return `<span class="state imp" title="앞 질문 ${s.imported}개는 대화 기록에서 불러왔습니다">앞 질문 ${s.imported}개 불러옴</span>`;
  return '';
}

function renderSessionList() {
  showView('sessions');
  const run = S.sessions.find(s => s.running);
  setLive(run ? `답 쓰는 중인 세션이 있습니다` : S.importing ? '예전 대화를 불러오는 중' : '세션을 고르면 질문이 보입니다', run ? 'run' : '');
  $('#smeta').textContent = `${S.sessions.length}개 · 최근에 움직인 세션이 위 · 누르면 그 세션의 질문이 보입니다`
    + (S.importing ? ' · 예전 대화를 불러오는 중' : '');
  $('#ss').innerHTML = S.sessions.map(s => {
    const t = sessTime(s);
    const meta = esc(folder(s.project)) + (s.count ? ` · 질문 ${s.count}` : '') + (s.files ? ` · 파일 ${s.files} · +${s.adds} −${s.dels}` : '');
    const title = (s.title || '').trim(), first = (s.first || '').trim();
    const main = title || first;
    return `<li class="q sc c${sessColor(s.sid)}" data-sid="${esc(s.sid)}" tabindex="0" role="button" title="${esc(s.project || '')}">`
      + `<div class="qn"><b>${t ? `${md(t)} ${hm(t)}` : ''}</b><span>${meta}</span>${sessionTags(s)}</div>`
      + (main ? `<p class="qt"><span>${esc(main)}</span></p>` : '<p class="qt none">아직 질문이 없습니다</p>')
      + (title && first ? `<p class="qf"><span class="lab">첫 질문</span>${esc(first)}</p>` : '') + '</li>';
  }).join('');
}

function openSession(sid) {
  if (dirty() && !confirm('저장하지 않은 고침이 있습니다. 버리고 다른 세션을 볼까요?')) return;
  const run = S.sessions.find(s => s.running);
  S.view = 'board';
  S.sid = sid;
  S.follow = !!run && run.sid === sid;
  resetCards();
  S.board = null;
  refresh();
}

function toList() {
  if (dirty() && !confirm('저장하지 않은 고침을 버리고 세션 목록으로 갈까요?')) return;
  S.view = 'sessions';
  S.follow = false;                                      // 다음 질문을 보내기 전까지는 목록에 머문다
  resetCards();
  S.sid = null; S.board = null;
  renderSessionList();
  scrollTo({ top: 0 });
}

$('#ss').addEventListener('click', e => {
  const li = e.target.closest('.sc');
  if (li) openSession(li.dataset.sid);
});
$('#tolist').addEventListener('click', toList);

function resetCards() {
  S.ed = null;
  closeFile(false);
  S.cards.forEach(el => el.remove());
  S.cards.clear(); S.full.clear();
  S.act = 0;
}

// ── 그리기 ──
function render() {
  const b = S.board;
  if (!b) return;
  S.color.clear(); S.qn.clear();
  b.questions.forEach(q => { S.color.set(q.id, (q.n - 1) % 8); S.qn.set(q.id, q.n); });
  if (S.act > 0 && !S.qn.has(S.act)) S.act = 0;
  showView('board');
  renderBoardHead(b);
  renderQuestions(b.questions);
  renderFiles(b.files);
  syncOpen();
  applyAct();
  const run = b.questions.filter(q => q.status === 'running').pop();
  if (run) setLive(`질문 ${run.n} · 답 쓰는 중`, 'run');
  else if (!b.questions.length) setLive('첫 질문을 기다리는 중');
  else setLive('다음 질문을 기다리는 중');
  scheduleLinks();
  [200, 500, 900, 1400].forEach(t => setTimeout(scheduleLinks, t));   // 카드가 올라오는 동안 선도 따라가게
}

function renderBoardHead(b) {
  const s = S.sessions.find(x => x.sid === b.sid) || {};
  const t = sessTime(s);
  const name = (b.title || s.title || '').trim();
  $('#btitle').innerHTML = `${name ? `<b>${esc(name)}</b>` : ''}<span>${esc(folder(b.project || s.project))}`
    + `${t ? ` · ${md(t)} ${hm(t)}` : ''} · 질문 ${b.questions.length}개</span>`;
  const note = $('#impnote');
  if (b.imported) {
    note.textContent = (b.imported >= b.questions.length ? '예전 대화에서 불러온 세션입니다. ' : `앞 질문 ${b.imported}개는 예전 대화에서 불러왔습니다. `)
      + '불러온 질문은 Claude가 파일 도구(Edit·Write)로 고친 파일만 되살렸습니다 — 명령어·파이썬으로 바뀐 파일은 '
      + '대화 기록에 내용이 남지 않아 보이지 않습니다.';
    note.classList.remove('hidden');
  } else {
    note.classList.add('hidden');
  }
}

function renderQuestions(qs) {
  $('#qs').innerHTML = qs.slice().reverse().map(q => {
    const st = q.status === 'running' ? '<span class="state run">답 쓰는 중</span>'
      : q.status === 'cut' ? '<span class="state cut">중간에 멈춤</span>'
      : q.status === 'merged' ? '<span class="state merged" title="답을 쓰는 중에 말을 보탰습니다. 그 뒤에 바뀐 것은 다음 질문 카드에 있습니다">도중에 말 보탬</span>'
      : q.imported ? '<span class="state imp" title="예전 대화에서 불러온 질문 — 파일 도구로 고친 파일만 되살렸습니다">불러옴</span>' : '';
    const meta = `${hm(q.started)} · 파일 ${q.files}` + (q.files ? ` · +${q.adds} −${q.dels}` : '');
    return `<li class="q ${cls(q.id)}" data-q="${q.id}" tabindex="0" role="button">`
      + `<div class="qn"><b>질문 ${q.n}</b><span>${meta}</span>${st}</div>`
      + `<p class="qt"><span>${esc((q.prompt || '(빈 질문)').trim())}</span></p></li>`;
  }).join('');
}

function renderFiles(files) {
  const box = $('#files');
  S.fmeta = files.length ? `${files.length}개 · 최근 질문이 고친 파일이 위 · 누르면 VS Code로 열림` : '아직 바뀐 파일이 없습니다';
  if (!S.open) $('#fmeta').textContent = S.fmeta;
  const keep = new Set();
  let k = 0;
  files.forEach((f, i) => {
    keep.add(f.pkey);
    let el = S.cards.get(f.pkey);
    const fresh = !el;
    if (fresh) {
      el = document.createElement('article');
      el.dataset.pkey = f.pkey;
      S.cards.set(f.pkey, el);
    }
    if (fresh || el.dataset.v !== f.v || (el._f && (el._f.ro !== f.ro || el._f.open !== f.open))) {
      el._f = f;
      el.dataset.v = f.v;
      fillCard(el);
      if (S.open) {
        // 목록이 가려져 있는 동안에는 움직임 없이 바꿔 둔다
      } else if (fresh) {
        el.classList.add('enter');
        el.style.setProperty('--d', `${Math.min(k++, 8) * 70}ms`);
        el.addEventListener('animationend', () => { el.classList.remove('enter'); scheduleLinks(); }, { once: true });
      } else {
        flash(el);
      }
    }
    el._f = f;
    if (box.children[i] !== el) box.insertBefore(el, box.children[i] || null);
  });
  for (const [pk, el] of S.cards) if (!keep.has(pk)) { el.remove(); S.cards.delete(pk); }
}

function flash(el) {
  el.classList.remove('flash');
  void el.offsetWidth;
  el.classList.add('flash');
  el.addEventListener('animationend', () => el.classList.remove('flash'), { once: true });
}

function chipsHTML(f) {
  return f.touch.map(t => t.src === 'user'
    ? `<span class="chip cg" data-q="${USER}">창에서 직접 고침</span>`
    : `<span class="chip ${cls(t.q)}" data-q="${t.q}">${esc(qlabel(t.q))} · ${TOUCH[t.k] || t.k}`
      + `${t.src === 'other' ? ' (명령어·파이썬)' : ''}${t.live ? ' · 쓰는 중' : ''}</span>`).join('');
}

function goneNote(f) {
  return f.state === 'deleted'
    ? `<p class="fnote">${esc(qlabel(f.touch[f.touch.length - 1].q))}에서 지운 파일입니다. 아래는 지우기 전 내용입니다.</p>` : '';
}

const counts = f => (f.adds || f.dels)
  ? ` <span class="fcount"><span class="add">+${f.adds}</span><span class="del">−${f.dels}</span></span>` : '';
const canCode = f => f.open === null && !!S.token;      // VS Code로 열 수 있나 (서버가 까닭 대신 null을 주면)

function fillCard(el) {
  const f = el._f;
  const code = canCode(f), win = !!f.readable;
  el.className = `fc ${cls(lastQ(f))}${f.state === 'deleted' ? ' gone' : ''}${code || win ? ' can' : ''}`;
  const btns = (code ? '<button type="button" class="fbtn vsc">VS Code로 열기</button>' : '')
    + (win ? '<button type="button" class="fbtn inwin">창에서 보기</button>' : '');
  const head = `<div class="fh"><span class="fp">${esc(f.path)}${counts(f)}</span>${btns ? `<span class="fbtns">${btns}</span>` : ''}`
    + `<div class="chips">${chipsHTML(f)}</div><p class="cnote hidden" role="status"></p></div>`;
  if (!f.readable) {
    el._groups = {};
    el.innerHTML = `${head}<p class="fnote">${NOTE[f.content] || '내용을 따라갈 수 없는 파일입니다.'}</p>`;
    return;
  }
  el._groups = f.groups || {};
  el.innerHTML = `${head}${goneNote(f)}<div class="code">${excerptLines(f)}</div>`;
}

// 통째로 지운 줄: 줄 번호 자리에 '−', 흐린 글에 질문 색 취소선. 4줄 넘게 이어지면 2줄만 보이고 접는다
const GHOST_FOLD = 4, GHOST_SHOW = 2, CLIP = /^… \d+줄 더$/;
function ghostRows(gs, groups) {
  const rows = [];
  for (const [, q, g] of gs) {
    const parts = String(groups[g] ? groups[g][2] : '').split('\n');
    parts.forEach((t, i) => rows.push([t, q, g, i === parts.length - 1 && i >= 300 && CLIP.test(t)]));
  }
  const fold = rows.length > GHOST_FOLD;
  let h = `<div class="ghost${fold ? ' fold' : ''}">`;
  rows.forEach(([t, q, g, clip], i) => {
    h += `<div class="ln gh ${cls(q)}${fold && i >= GHOST_SHOW ? ' more' : ''}" data-q="${q}" data-g="${g}">`
      + `<span class="no">−</span><span class="tx">${clip ? `<i class="gclip">${esc(t)}</i>` : `<del>${esc(t)}</del>`}</span></div>`;
  });
  if (fold) h += `<div class="gmore" role="button" tabindex="0">지운 줄 ${rows.length - GHOST_SHOW}개 더 — 누르면 펼침</div>`;
  return h + '</div>';
}

function lineHTML(no, segs, groups) {
  let a = 0, b = segs.length;
  while (a < b && segs[a][0] === null && segs[a][3] === 'pre') a++;
  while (b > a && segs[b - 1][0] === null && segs[b - 1][3] === 'post') b--;
  let h = '';
  for (const [t, q, g] of segs.slice(a, b)) {
    if (t === null) {                                    // 줄 안에서 지운 글: 그 자리에 흐린 글 + 취소선
      const was = groups[g] ? groups[g][2] : '';
      h += was ? `<del class="dt ${cls(q)}" data-q="${q}" data-g="${g}">${esc(was)}</del>`
        : `<span class="dm ${cls(q)}" data-q="${q}" data-g="${g}"></span>`;
      continue;
    }
    if (q === 0) { h += esc(t); continue; }
    const isNew = groups[g] && groups[g][1] === 'new';
    h += `<mark class="h ${cls(q)}${isNew ? ' new' : ''}" data-q="${q}" data-g="${g}">${esc(t)}</mark>`;
  }
  return (a ? ghostRows(segs.slice(0, a), groups) : '')
    + `<div class="ln"><span class="no">${no}</span><span class="tx">${h}</span></div>`
    + (b < segs.length ? ghostRows(segs.slice(b), groups) : '');
}

function openGhost(e) {
  const m = e.target.closest('.gmore');
  if (!m) return false;
  m.parentElement.classList.add('open');
  scheduleLinks();
  return true;
}

function excerptLines(f) {
  let h = '', next = 0;
  for (const b of f.blocks) {
    if (b.at > next) h += `<div class="skip">⋯ ${b.at - next}줄</div>`;
    b.lines.forEach((segs, i) => { h += lineHTML(b.at + i + 1, segs, f.groups); });
    next = b.at + b.lines.length;
  }
  if (!f.nlines) h += '<div class="skip">빈 파일</div>';
  else if (next < f.nlines) h += `<div class="skip">⋯ ${f.nlines - next}줄${f.more ? ' · 칠한 곳이 더 있습니다' : ''}</div>`;
  return h;
}

function allLines(lines, groups) {
  return lines.map((segs, i) => lineHTML(i + 1, segs, groups)).join('') || '<div class="skip">빈 파일</div>';
}

// ── VS Code로 열기: 실제 파일을 처음 칠한 줄로 ──
function cardNote(card, text, kind = '', ms = 0) {
  const p = card.querySelector('.cnote');
  if (!p) return;
  p.className = 'cnote' + (kind ? ' ' + kind : '');
  p.textContent = text;
  clearTimeout(card._noteT);
  if (ms) card._noteT = setTimeout(() => { p.classList.add('hidden'); scheduleLinks(); }, ms);
  scheduleLinks();
}

async function openInCode(pk) {
  const card = S.cards.get(pk);
  if (!card || card._opening) return;
  card._opening = true;
  cardNote(card, 'VS Code로 여는 중…');
  let r = null, d = {};
  try {
    r = await post('/api/open', { sid: S.sid, pkey: pk });
    d = await r.json().catch(() => ({}));
  } catch (e) {
    d = { ok: false, msg: '보기 서버와 연결이 끊겨 열지 못했습니다' };
  }
  card._opening = false;
  const now = S.cards.get(pk);
  if (!now) return;
  if (r && r.ok && d.ok) cardNote(now, `VS Code로 열었습니다 · ${d.line}번째 줄`, 'ok', 5000);
  else cardNote(now, d.msg || 'VS Code로 열지 못했습니다', 'warn');
}

// ── 파일 열기: 목록 자리에 그 파일 전체 ──
function openFile(pk) {
  const card = S.cards.get(pk);
  if (!card || !card._f.readable) return;
  if (!S.open) S.listY = scrollY;
  S.open = pk;
  hideTip();
  $('.fcol').classList.add('opened');
  $('#fhead').textContent = '열린 파일';
  $('#fmeta').textContent = '‘목록으로’나 Esc를 누르면 돌아갑니다';
  showOpen(true, false);
}

function readTools(f) {
  if (f.ro === undefined || !S.token) return '';
  return f.ro ? `<span class="ro">읽기만 · ${esc(f.ro)}</span>` : '<button type="button" class="edit">고치기</button>';
}

async function showOpen(jump, changed) {
  const pk = S.open;
  const card = S.cards.get(pk);
  if (!card) { closeFile(false); return; }
  const f = card._f;
  let full = S.full.get(pk);
  if (!full || full.v !== f.v) {
    try {
      const d = await getJSON(`/api/file?sid=${encodeURIComponent(S.sid)}&pkey=${encodeURIComponent(pk)}`);
      if (d && d.lines) { full = d; S.full.set(pk, d); }
    } catch (e) { /* 못 받으면 작은 그림으로라도 연다 */ }
  }
  if (S.open !== pk || !S.cards.has(pk) || S.ed) return;  // 그사이 닫았거나, 다른 파일을 열었거나, 고치기 시작했다
  const keepY = scrollY;
  const el = document.createElement('article');
  el.className = `fc open ${cls(lastQ(f))}${f.state === 'deleted' ? ' gone' : ''}`;
  el.dataset.pkey = pk;
  el._f = f;
  el._groups = full ? full.groups : (f.groups || {});
  el.innerHTML = `<div class="oh"><button type="button" class="back">← 목록으로</button><span class="fp">${esc(f.path)}${counts(f)}</span>`
    + `${readTools(f)}<div class="chips">${chipsHTML(f)}</div><p class="ohmsg hidden"></p></div>${goneNote(f)}`
    + `<div class="code">${full ? allLines(full.lines, full.groups) : excerptLines(f)}</div>`;
  const box = $('#open');
  box.replaceChildren(el);
  box.classList.remove('hidden');
  S.openEl = el;
  const nt = S.notice;                                   // 저장 직후 알림은 화면을 다시 그려도 잠시 남긴다
  if (nt && nt.pk === pk && Date.now() - nt.t < 8000) ohMsg(nt.text, nt.kind);
  applyAct();
  if (jump) {                                            // 처음 칠한 곳까지 내려간다
    const first = el.querySelector('.code mark.h, .code .dm, .code del.dt, .code .gh');
    const y = first ? first.getBoundingClientRect().top + scrollY - 210 : el.getBoundingClientRect().top + scrollY - 84;
    scrollTo({ top: Math.max(0, y) });
    el.querySelector('.back').focus({ preventScroll: true });
  } else {
    scrollTo({ top: keepY });
  }
  if (changed) flash(el);
  scheduleLinks();
}

function syncOpen() {
  if (!S.open) return;
  const card = S.cards.get(S.open);
  if (S.ed) { edWatch(card); return; }                    // 고치는 중에는 화면을 갈아엎지 않는다
  if (!card || !card._f.readable) { closeFile(false); return; }
  if (!S.openEl || S.openEl._f.v !== card._f.v || S.openEl._f.ro !== card._f.ro) showOpen(false, !!S.openEl);
}

function closeFile(restore = true) {
  if (!S.open) return;
  S.ed = null;
  S.open = null;
  S.openEl = null;
  $('#open').replaceChildren();
  $('#open').classList.add('hidden');
  $('.fcol').classList.remove('opened');
  $('#fhead').textContent = '바뀐 파일';
  $('#fmeta').textContent = S.fmeta;
  hideTip();
  if (restore) scrollTo({ top: S.listY });
  scheduleLinks();
}

function ohMsg(text, kind = '', action = '') {
  const p = S.openEl && S.openEl.querySelector('.ohmsg');
  if (!p) return;
  p.className = 'ohmsg' + (kind ? ' ' + kind : '');
  p.innerHTML = esc(text) + (action ? ` <button type="button" class="force">${esc(action)}</button>` : '');
}

// ── 직접 고치기: 칠한 글을 뒤에 깔고, 그 위에 글자만 투명한 글상자를 겹친다 ──
// 글자 크기·줄 높이·줄바꿈이 둘이 같아서 칠이 글자 자리에 맞는다. 고친 곳은 치는 대로 회색(USER)으로 칠한다.
async function startEdit() {
  const pk = S.open, card = S.cards.get(pk);
  if (!card || S.ed) return;
  const btn = S.openEl && $('.oh .edit', S.openEl);
  if (btn) btn.disabled = true;
  let d;
  try {
    d = await getJSON(`/api/doc?sid=${encodeURIComponent(S.sid)}&pkey=${encodeURIComponent(pk)}`);
  } catch (e) {
    d = { ok: false, msg: '보기 서버에서 파일을 받지 못했습니다' };
  }
  if (S.open !== pk || S.ed) return;
  if (btn) btn.disabled = false;
  if (!d.ok) { ohMsg(d.msg || '고칠 수 없는 파일입니다', 'warn'); return; }
  S.ed = edFromDoc(pk, d, card._f.v);
  drawEditor();
}

function addMarks(m, at, qs) {
  const a = m.get(at);
  if (!a) { m.set(at, qs.slice()); return; }
  for (const q of qs) if (!a.includes(q)) a.push(q);
}

function copyMarks(m) {
  const o = new Map();
  for (const [k, v] of m) o.set(k, v.slice());
  return o;
}

function edFromDoc(pk, d, v) {
  // 서버가 칠해 보낸 줄들을 글자마다의 칠(q)·옅은 칠(n)·지운 자리(marks)로 편다
  const text = d.text, groups = d.groups || {};
  const q = new Int32Array(text.length), n = new Uint8Array(text.length), marks = new Map();
  let pos = 0, ok = true;
  outer: for (let i = 0; i < d.lines.length; i++) {
    if (i) { if (text[pos] !== '\n') { ok = false; break; } pos++; }
    for (const [t, qq, g] of d.lines[i]) {
      if (t === null) { addMarks(marks, pos, [qq]); continue; }
      if (!text.startsWith(t, pos)) { ok = false; break outer; }
      if (qq) {
        q.fill(qq, pos, pos + t.length);
        if (groups[g] && groups[g][1] === 'new') n.fill(1, pos, pos + t.length);
      }
      pos += t.length;
    }
  }
  if (ok && !(pos === text.length || (pos === text.length - 1 && text[pos] === '\n'))) ok = false;
  if (!ok) { q.fill(0); n.fill(0); marks.clear(); }       // 칠이 글과 맞지 않으면 칠 없이 고친다
  return {
    pk, v, base: d.base, text0: text, text, q0: q.slice(), n0: n.slice(), m0: copyMarks(marks),
    q, n, marks, box: null, ta: null, saving: false, stale: false, err: false, hint: '',
  };
}

function edLine(ed, a, b) {
  // 글자 a..b(줄바꿈 앞까지) → 한 줄. 지운 자리 표시는 폭이 없어 글자 자리를 밀지 않는다
  const t = ed.text, on = q => (S.act && S.act === q ? ' on' : '');
  let h = '', i = a;
  const mk = at => { const ms = ed.marks.get(at); if (ms) for (const qq of ms) h += `<span class="dm ${cls(qq)}${on(qq)}" data-q="${qq}"></span>`; };
  while (i < b) {
    mk(i);
    let j = i + 1;
    while (j < b && ed.q[j] === ed.q[i] && ed.n[j] === ed.n[i] && !ed.marks.has(j)) j++;
    const qq = ed.q[i], s = esc(t.slice(i, j));
    h += qq === 0 ? s : `<mark class="h ${cls(qq)}${ed.n[i] ? ' new' : ''}${on(qq)}" data-q="${qq}">${s}</mark>`;
    i = j;
  }
  mk(b);
  return `<div class="ln"><span class="no"></span><span class="tx">${h}</span></div>`;
}

function edRenderAll(ed) {
  const t = ed.text;
  let h = '', a = 0;
  for (;;) {
    const b = t.indexOf('\n', a);
    h += edLine(ed, a, b < 0 ? t.length : b);
    if (b < 0) break;
    a = b + 1;
  }
  ed.box.innerHTML = h;
}

function countNL(s, a, b) {
  let n = 0;
  for (let i = s.indexOf('\n', a); i !== -1 && i < b; i = s.indexOf('\n', i + 1)) n++;
  return n;
}

function edRenderLines(ed, la, lb, lb2, p) {
  // 바뀐 줄만 다시 그린다: 예전 la..lb 줄 → 지금 la..lb2 줄 (줄 번호는 CSS가 센다)
  const t = ed.text;
  let a = p > 0 ? t.lastIndexOf('\n', p - 1) + 1 : 0, h = '';
  for (let i = la; i <= lb2; i++) {
    let b = t.indexOf('\n', a);
    if (b < 0) b = t.length;
    h += edLine(ed, a, b);
    a = b + 1;
  }
  const tpl = document.createElement('template');
  tpl.innerHTML = h;
  const kids = ed.box.children, ref = kids[lb + 1] || null;
  for (let i = lb; i >= la; i--) if (kids[i]) kids[i].remove();
  ed.box.insertBefore(tpl.content, ref);
}

function edInput() {
  const ed = S.ed;
  if (!ed) return;
  const ta = ed.ta, old = ed.text, cur = ta.value;
  if (cur === old) return;
  ed.err = false;
  if (cur === ed.text0) {                                // 처음 글로 돌아오면 칠도 처음대로
    ed.text = cur; ed.q = ed.q0.slice(); ed.n = ed.n0.slice(); ed.marks = copyMarks(ed.m0);
    edRenderAll(ed);
    edAfter();
    return;
  }
  // 바뀐 구간: 앞뒤로 같은 글자를 걷어 낸다. 뒤쪽은 글자 커서 뒤까지만 (같은 글자를 이어 칠 때 자리가 밀리지 않게)
  const c = ta.selectionEnd;
  let s = 0;
  const sMax = Math.max(0, Math.min(old.length, cur.length, cur.length - c));
  while (s < sMax && old.charCodeAt(old.length - 1 - s) === cur.charCodeAt(cur.length - 1 - s)) s++;
  let p = 0;
  const pMax = Math.min(old.length, cur.length) - s;
  while (p < pMax && old.charCodeAt(p) === cur.charCodeAt(p)) p++;
  const de = old.length - s, ie = cur.length - s;        // old[p..de) 가 cur[p..ie) 로 바뀜

  const q = new Int32Array(cur.length), n = new Uint8Array(cur.length);
  q.set(ed.q.subarray(0, p)); q.fill(USER, p, ie); q.set(ed.q.subarray(de), ie);
  n.set(ed.n.subarray(0, p)); n.set(ed.n.subarray(de), ie);
  let lostOld = false;                                   // 원래 있던 글을 지웠나 (내가 친 글을 지운 것은 빼고)
  for (let i = p; i < de; i++) if (ed.q[i] !== USER) { lostOld = true; break; }
  const marks = new Map();
  for (const [at, qs] of ed.marks) {
    if (at <= p) addMarks(marks, at, qs);
    else if (at >= de) addMarks(marks, at + ie - de, qs);
  }
  if (lostOld && ie === p) addMarks(marks, p, [USER]);

  const la = countNL(old, 0, p), lb = la + countNL(old, p, de), lb2 = la + countNL(cur, p, ie);
  ed.text = cur; ed.q = q; ed.n = n; ed.marks = marks;
  edRenderLines(ed, la, lb, lb2, p);
  edAfter();
}

function edAfter() {
  const ed = S.ed;
  ed.ta.scrollTop = 0;
  ed.ta.scrollLeft = 0;
  edHint();
  scheduleLinks();
}

function edHint() {
  const ed = S.ed;
  if (!ed || ed.err) return;
  const run = S.board && S.board.questions.some(q => q.status === 'running');
  let text, kind = '';
  if (ed.stale) { text = 'Claude가 그사이 이 파일을 고쳤을 수 있습니다. 저장할 때 파일이 바뀌었으면 알려 드립니다.'; kind = 'warn'; }
  else if (run) { text = '질문에 답을 쓰는 중입니다. 답이 끝난 뒤 저장하세요.'; kind = 'warn'; }
  else text = dirty() ? '고친 곳은 회색으로 칠해집니다 · Ctrl+S로 저장' : '글을 눌러 고치세요 · 고친 곳은 회색으로 칠해집니다';
  if (ed.hint === kind + text) return;
  ed.hint = kind + text;
  ohMsg(text, kind);
}

function edWatch(card) {
  const ed = S.ed;
  if (card && card._f.v !== ed.v) ed.stale = true;
  edHint();
}

function drawEditor() {
  const ed = S.ed, card = S.cards.get(ed.pk), f = card._f;
  const keepY = scrollY;
  const el = document.createElement('article');
  el.className = `fc open editing ${cls(lastQ(f))}`;
  el.dataset.pkey = ed.pk;
  el._f = f;
  el._groups = {};
  el.innerHTML = `<div class="oh"><button type="button" class="back">← 목록으로</button><span class="fp">${esc(f.path)}${counts(f)}</span>`
    + '<span class="acts"><button type="button" class="quit">그만두기</button><button type="button" class="primary go save">저장</button></span>'
    + `<div class="chips">${chipsHTML(f)}</div><p class="ohmsg"></p></div>`
    + '<div class="code ed"><div class="edw"><div class="edb" aria-hidden="true"></div>'
    + `<textarea class="eta" spellcheck="false" autocomplete="off" autocapitalize="off" aria-label="${esc(f.path)} 고치기"></textarea>`
    + '</div></div>';
  $('#open').replaceChildren(el);
  S.openEl = el;
  ed.box = $('.edb', el);
  ed.ta = $('.eta', el);
  edRenderAll(ed);
  ed.ta.value = ed.text;
  ed.ta.addEventListener('input', edInput);
  ed.ta.addEventListener('scroll', () => { ed.ta.scrollTop = 0; ed.ta.scrollLeft = 0; });
  edHint();
  scrollTo({ top: keepY });
  ed.ta.focus({ preventScroll: true });
  ed.ta.setSelectionRange(0, 0);
  applyAct();
  scheduleLinks();
}

function quitEdit() {
  if (!S.ed) return;
  if (dirty() && !confirm('저장하지 않은 고침을 버릴까요?')) return;
  S.ed = null;
  showOpen(false, false);
}

async function saveEdit(force = false) {
  const ed = S.ed;
  if (!ed || ed.saving) return;
  if (!dirty()) { ed.err = true; ohMsg('바뀐 것이 없습니다'); return; }
  ed.saving = true;
  const btn = $('.oh .save', S.openEl);
  if (btn) btn.disabled = true;
  ed.err = true;
  ohMsg('저장하는 중…');
  let r = null, d = {};
  try {
    r = await post('/api/save', { sid: S.sid, pkey: ed.pk, base: ed.base, text: ed.text, force });
    d = await r.json().catch(() => ({}));
  } catch (e) {
    d = { ok: false, msg: '보기 서버와 연결이 끊겨 저장하지 못했습니다. 고친 글은 그대로 있습니다' };
  }
  if (S.ed !== ed) return;
  ed.saving = false;
  if (btn) btn.disabled = false;
  if (r && r.ok && d.ok) {
    S.ed = null;
    S.full.delete(ed.pk);
    S.notice = { pk: ed.pk, t: Date.now(), kind: d.note ? 'warn' : 'ok',
      text: d.note || (d.same ? '바뀐 것이 없어 그대로 두었습니다' : '저장했습니다 · 고친 곳은 회색으로 남습니다') };
    await showOpen(false, false);
    refresh();
    return;
  }
  ohMsg(d.msg || (r && r.status === 403 ? '저장 요청이 거절됐습니다. 창을 닫았다 다시 열어 주세요' : '저장하지 못했습니다'),
    'warn', d.code === 'running' ? '그래도 저장' : '');
}

window.addEventListener('beforeunload', e => {
  if (dirty()) { e.preventDefault(); e.returnValue = ''; }
});

// ── 질문 하나만 진하게 ──
function setAct(id) {
  S.act = S.act === id ? 0 : id;
  applyAct();
  drawLinks();
}

function applyAct() {
  $('#board').classList.toggle('act', !!S.act);
  $$('#board .on').forEach(e => e.classList.remove('on'));
  if (S.act) $$(`#board [data-q="${S.act}"]`).forEach(e => e.classList.add('on'));
}

$('#qs').addEventListener('click', e => {
  const li = e.target.closest('.q');
  if (li) setAct(Number(li.dataset.q));
});

$('#files').addEventListener('click', e => {
  if (openGhost(e)) return;
  const card = e.target.closest('.fc');
  if (!card || !card._f) return;
  const pk = card.dataset.pkey, f = card._f;
  if (e.target.closest('.fbtn.inwin')) { openFile(pk); return; }
  if (e.target.closest('.fbtn.vsc')) { openInCode(pk); return; }
  const chip = e.target.closest('.chip');
  if (chip && chip.dataset.q !== '-1') { setAct(Number(chip.dataset.q)); return; }
  const sel = getSelection();
  if (sel && !sel.isCollapsed && card.contains(sel.anchorNode)) return;   // 글을 고르던 중이면 열지 않는다
  if (canCode(f)) openInCode(pk);                        // 카드를 누르면 VS Code로 (안 되면 이 창에서)
  else if (f.readable) openFile(pk);
});

$('#open').addEventListener('click', e => {
  if (e.target.closest('.back')) {
    if (dirty() && !confirm('저장하지 않은 고침을 버리고 목록으로 갈까요?')) return;
    closeFile();
    return;
  }
  if (e.target.closest('.oh .edit')) { startEdit(); return; }
  if (e.target.closest('.oh .quit')) { quitEdit(); return; }
  if (e.target.closest('.oh .save')) { saveEdit(); return; }
  if (e.target.closest('.ohmsg .force')) { saveEdit(true); return; }
  if (openGhost(e)) return;
  const hit = e.target.closest('.chip, mark.h, .dm, del.dt, .gh');
  if (hit && hit.dataset.q !== '-1') setAct(Number(hit.dataset.q));
});

document.addEventListener('keydown', e => {
  if (S.ed && (e.ctrlKey || e.metaKey) && !e.altKey && e.code === 'KeyS') { e.preventDefault(); saveEdit(); return; }
  if (e.key === 'Escape' && S.open && !S.ed) { closeFile(); return; }   // 고치는 중에는 Esc로 닫지 않는다
  if (e.key === 'Escape' && S.view === 'board' && !S.ed) { toList(); return; }   // 파일이 닫혀 있으면 세션 목록으로
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const t = e.target;
  if (t.classList && (t.classList.contains('q') || t.classList.contains('gmore'))) { e.preventDefault(); t.click(); }
});

// ── 질문과 칠한 곳을 잇는 선 ──
let raf = 0;
function scheduleLinks() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; drawLinks(); }); }

function firstVisible(card, q) {
  const marks = [...card.querySelectorAll(`.code [data-q="${q}"]`)].filter(m => m.getClientRects().length);
  if (card === S.openEl && marks.length) {               // 열린 파일: 지금 화면에 보이는 칠부터 잇는다(스크롤하면 따라간다)
    const oh = card.querySelector('.oh');
    const top = oh ? oh.getBoundingClientRect().bottom : 0;
    const seen = marks.find(m => { const r = m.getBoundingClientRect(); return r.bottom > top && r.top < innerHeight; });
    if (seen) return seen;
  }
  return marks[0] || card.querySelector(`.chip[data-q="${q}"]`);
}

function drawLinks() {
  const svg = $('#links'), board = $('#board');
  if (!S.board || board.classList.contains('hidden') || getComputedStyle(svg).display === 'none') { svg.innerHTML = ''; return; }
  const B = board.getBoundingClientRect(), Q = $('#qcol').getBoundingClientRect();
  const cards = S.open ? (S.openEl ? [S.openEl] : []) : [...S.cards.values()];
  let h = '';
  for (const q of S.board.questions) {
    const item = $(`.q[data-q="${q.id}"]`);
    if (!item) continue;
    const r1 = item.getBoundingClientRect();
    if (r1.bottom < Q.top + 4 || r1.top > Q.bottom - 4) continue;      // 목록 안에서 스크롤되어 안 보이면 잇지 않음
    const color = getComputedStyle(item).getPropertyValue('--hs').trim();
    const x1 = r1.right - B.left, y1 = r1.top + Math.min(r1.height / 2, 24) - B.top;
    const state = S.act ? (S.act === q.id ? 'on' : 'dim') : '';
    for (const card of cards) {
      const t = firstVisible(card, q.id);
      if (!t) continue;
      const rr = t.getClientRects()[0] || t.getBoundingClientRect();
      const C = card.getBoundingClientRect();
      const x2 = C.left - B.left - 2, y2 = rr.top + rr.height / 2 - B.top, mx = (x1 + x2) / 2;
      h += `<path class="${state}" data-q="${q.id}" d="M${x1.toFixed(1)} ${y1.toFixed(1)} C${mx.toFixed(1)} ${y1.toFixed(1)}, `
        + `${mx.toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}" stroke="${color}"/>`
        + `<circle class="${state}" cx="${(x2 - 2).toFixed(1)}" cy="${y2.toFixed(1)}" r="3" fill="${color}"/>`;
    }
  }
  svg.innerHTML = h;
}

window.addEventListener('resize', scheduleLinks);
window.addEventListener('scroll', () => { scheduleLinks(); hideTip(); }, { passive: true });
$('#qcol').addEventListener('scroll', scheduleLinks, { passive: true });
if (document.fonts) document.fonts.ready.then(scheduleLinks);

// ── 마우스를 올리면: 어느 질문이 무엇을 했는지, 바뀌기 전 글 ──
const tip = $('#tip');
let tipFor = null;
function hideTip() { tip.classList.add('hidden'); tipFor = null; }

document.addEventListener('mousemove', e => {
  const m = e.target.closest ? e.target.closest('mark.h, .dm, del.dt, .gh') : null;
  if (!m) { if (tipFor) hideTip(); return; }
  if (m !== tipFor) {
    tipFor = m;
    const card = m.closest('.fc');
    const g = card && card._groups ? card._groups[m.dataset.g] : null;
    const q = Number(m.dataset.q), kind = g ? g[1] : 'chg';
    const touch = card && card._f ? card._f.touch.find(t => t.q === q) : null;
    let h = `<b>${esc(qlabel(q))}</b> · ${KIND[kind] || '바꿈'}${touch && touch.src === 'other' ? ' · 명령어·파이썬으로' : ''}`;
    const qq = S.board && S.board.questions.find(x => x.id === q);
    if (qq) h += `<div class="lab">${esc((qq.prompt || '').trim().split('\n')[0].slice(0, 80))}</div>`;
    if (g && g[2] && kind === 'chg') {                  // 지운 글은 제자리에 보이므로 바뀌기 전 글만
      const was = g[2].length > 600 ? g[2].slice(0, 600) + '…' : g[2];
      h += `<div class="lab">바뀌기 전</div><div class="was">${esc(was)}</div>`;
    }
    tip.innerHTML = h;
    tip.classList.remove('hidden');
  }
  const w = tip.offsetWidth, ht = tip.offsetHeight;
  let x = e.clientX + 14, y = e.clientY + 18;
  if (x + w > innerWidth - 8) x = Math.max(8, innerWidth - w - 8);
  if (y + ht > innerHeight - 8) y = Math.max(8, e.clientY - ht - 12);
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
});

connect();
refresh();
