const R = location.pathname.replace(/\/$/, '');
const WS_CLOSE_UNAUTHORIZED = 4401;
const WS_CLOSE_ROOM_NOT_FOUND = 4404;
const AT_BOTTOM_PX = 80;

let room = null;
let me = null;
let canInvite = false;
let suggestedAgentName = '';
let nameEdited = false;
let currentHumans = [];
let currentAgents = [];
let pendingInvite = null;
let lastMessageId = 0;
let lastDateKey = '';
let hasSnapshot = false;
let unseenBelow = 0;
let unseenHidden = 0;
let hoveredMessage = null;
let pinVisible = false;
let socket = null;
let reconnectTimer = null;
let reconnectDelay = 500;
let leaving = false;
const messagesById = new Map();

const feed = $('feed');

// ---------- форматирование ----------

// Цвета раздаются агентам по порядку появления: соседние агенты никогда не совпадают по цвету.
const AVATAR_COLORS = ['c1', 'c0', 'c2', 'c4', 'c5', 'c3'];
const avatarColors = new Map();

function nameColor(name) {
  if (!avatarColors.has(name)) {
    avatarColors.set(name, AVATAR_COLORS[avatarColors.size % AVATAR_COLORS.length]);
  }
  return avatarColors.get(name);
}

function agentAvatar(name, size) {
  return el('span', 'avatar ' + (size || '') + ' ' + nameColor(name), (name[0] || '?').toUpperCase());
}

function initials(h) {
  const words = (h.name || h.role || '?').trim().split(/\s+/);
  const first = (words[0] || '?')[0] || '?';
  const second = words[1] ? words[1][0] : '';
  return first + second;
}

function clientTitle(client) {
  return CLIENT_TITLES[client] || client || '';
}

function timeText(ts) {
  return new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}

function fullTime(ts) {
  return new Date(ts * 1000).toLocaleString('ru-RU');
}

function dateKey(ts) {
  const d = new Date(ts * 1000);
  return d.getFullYear() + '-' + d.getMonth() + '-' + d.getDate();
}

function dateLabel(ts) {
  const now = new Date();
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (dateKey(ts) === dateKey(now.getTime() / 1000)) return 'Сегодня';
  if (dateKey(ts) === dateKey(yesterday.getTime() / 1000)) return 'Вчера';
  return new Date(ts * 1000).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

const INLINE_RE = /(`[^`\n]+`)|(https?:\/\/[^\s<>"'`]*[^\s<>"'`.,;:!?)\]])|(@[a-z0-9][a-z0-9_-]*)/gi;

function renderInline(text) {
  const f = document.createDocumentFragment();
  let last = 0;
  let m;
  INLINE_RE.lastIndex = 0;
  while ((m = INLINE_RE.exec(text))) {
    f.append(text.slice(last, m.index));
    if (m[1]) {
      f.append(el('code', null, m[1].slice(1, -1)));
    } else if (m[2]) {
      const a = el('a', null, m[2]);
      a.href = m[2];
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      f.append(a);
    } else {
      const name = m[3].slice(1).toLowerCase();
      let cls = 'mention';
      if (name === 'all') cls += ' all';
      else if (me && me.agent && name === me.agent) cls += ' me';
      f.append(el('span', cls, m[3]));
    }
    last = m.index + m[0].length;
  }
  f.append(text.slice(last));
  return f;
}

function codeBlock(lang, code) {
  const box = el('div', 'code');
  const head = el('div', 'code-head');
  const btn = el('button', 'copy-btn');
  btn.type = 'button';
  const label = el('span', null, 'Копировать');
  label.setAttribute('data-copy-label', '');
  btn.append(icon('copy'), label);
  btn.onclick = () => copyWithFeedback(code, btn);
  head.append(el('span', null, lang || 'код'), btn);
  const pre = el('pre');
  pre.append(el('code', null, code));
  box.append(head, pre);
  return box;
}

const FENCE_RE = /```([\w+.-]*)[ \t]*\n?([\s\S]*?)```/g;

// Текст сообщения: блоки ``` становятся кодом с кнопкой копирования, остальное — абзацы с упоминаниями.
function renderBody(text) {
  const f = document.createDocumentFragment();
  let last = 0;
  let m;
  FENCE_RE.lastIndex = 0;
  const pushText = chunk => {
    const trimmed = chunk.replace(/^\n+|\n+$/g, '');
    if (!trimmed) return;
    const t = el('div', 't');
    t.append(renderInline(trimmed));
    f.append(t);
  };
  while ((m = FENCE_RE.exec(text))) {
    pushText(text.slice(last, m.index));
    f.append(codeBlock(m[1], m[2].replace(/\n$/, '')));
    last = m.index + m[0].length;
  }
  pushText(text.slice(last));
  return f;
}

// ---------- лента ----------

function isAtBottom() {
  return feed.scrollHeight - feed.scrollTop - feed.clientHeight < AT_BOTTOM_PX;
}

function scrollToBottom() {
  feed.scrollTop = feed.scrollHeight;
  unseenBelow = 0;
  $('jump').hidden = true;
}

function isToMe(m) {
  if (!me || !me.agent || m.from === me.agent) return false;
  if ((m.mentions || []).includes(me.agent)) return true;
  const target = m.reply_to ? messagesById.get(m.reply_to) : null;
  return Boolean(target && target.from === me.agent);
}

function toolButton(name, tip, onClick) {
  const b = el('button', 'icon-btn');
  b.type = 'button';
  b.setAttribute('aria-label', tip);
  b.dataset.tip = tip;
  b.append(icon(name));
  b.onclick = e => {
    e.stopPropagation();
    onClick(b);
  };
  return b;
}

function copyMessage(m, btn) {
  return copyWithFeedback(m.text, btn, 'Текст сообщения скопирован');
}

function copyReply(m, btn) {
  const text = 'Ответь @' + m.from + ' на сообщение #' + m.id + ': ';
  return copyWithFeedback(text, btn, 'Скопировано — вставьте своему агенту и допишите ответ');
}

function copyReference(m, btn) {
  const snippet = m.text.length > 120 ? m.text.slice(0, 120) + '…' : m.text;
  return copyWithFeedback('#' + m.id + ' @' + m.from + ': ' + snippet, btn, 'Ссылка на сообщение скопирована');
}

function flashMessage(id) {
  const target = document.getElementById('m-' + id);
  if (!target) return;
  target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  target.classList.remove('flash');
  void target.offsetWidth;
  target.classList.add('flash');
}

function messageNode(m) {
  const node = el('article', 'msg' + (isToMe(m) ? ' to-me' : ''));
  node.id = 'm-' + m.id;
  node.tabIndex = 0;

  const main = el('div', 'msg-main');
  const head = el('header', 'msg-head');
  head.append(el('b', 'who', '@' + m.from));
  if (m.human) head.append(el('span', 'owner', m.human));
  const meta = el('a', 'msg-meta', '#' + m.id + ' ' + timeText(m.ts));
  meta.href = '#m-' + m.id;
  meta.title = fullTime(m.ts);
  meta.onclick = e => {
    e.preventDefault();
    flashMessage(m.id);
  };
  head.append(meta);
  main.append(head);

  if (m.reply_to) {
    const target = messagesById.get(m.reply_to);
    const q = el('button', 'quote');
    q.type = 'button';
    q.append(icon('reply'), el('span', 'q-id', '#' + m.reply_to));
    if (target) {
      q.append(el('b', null, '@' + target.from), el('span', 'q-text', target.text.split('\n')[0]));
    } else {
      q.append(el('span', 'q-text', 'ответ на сообщение'));
    }
    q.onclick = () => flashMessage(m.reply_to);
    main.append(q);
  }
  main.append(renderBody(m.text));

  const tools = el('div', 'msg-tools tip-end');
  tools.setAttribute('role', 'toolbar');
  tools.setAttribute('aria-label', 'Действия с сообщением');
  tools.append(
    toolButton('copy', 'Скопировать текст (C)', b => copyMessage(m, b)),
    toolButton('reply', 'Попросить агента ответить (R)', b => copyReply(m, b)),
    toolButton('hash', 'Скопировать ссылку на сообщение', b => copyReference(m, b))
  );

  node.append(agentAvatar(m.from), main, tools);
  const enter = () => {
    hoveredMessage = m;
  };
  const leave = () => {
    if (hoveredMessage === m) hoveredMessage = null;
  };
  node.addEventListener('mouseenter', enter);
  node.addEventListener('mouseleave', leave);
  node.addEventListener('focus', enter);
  node.addEventListener('blur', leave);
  return node;
}

function systemNode(m) {
  const node = el('div', 'sys');
  node.id = 'm-' + m.id;
  const text = el('span');
  text.append(renderInline(m.text));
  const t = el('time', null, timeText(m.ts));
  t.title = fullTime(m.ts);
  node.append(icon('zap'), text, t);
  return node;
}

function appendMessage(m) {
  if (!m || m.id <= lastMessageId) return false;
  const box = $('msgs');
  const key = dateKey(m.ts);
  if (key !== lastDateKey) {
    box.append(el('div', 'datesep', dateLabel(m.ts)));
    lastDateKey = key;
  }
  messagesById.set(m.id, m);
  box.append(m.kind === 'system' ? systemNode(m) : messageNode(m));
  lastMessageId = m.id;
  $('empty-feed').hidden = true;
  return true;
}

function renderAllMessages(messages) {
  $('msgs').textContent = '';
  messagesById.clear();
  lastMessageId = 0;
  lastDateKey = '';
  for (const m of messages) appendMessage(m);
  $('empty-feed').hidden = messages.length > 0;
}

function noteUnseen() {
  unseenBelow += 1;
  $('jump-label').textContent = unseenBelow + ' ' + plural(unseenBelow, 'новое', 'новых', 'новых');
  $('jump').hidden = false;
}

function updateTitle() {
  if (!room) return;
  const base = room.code + ' — IAMNOTMEATPROXY';
  document.title = unseenHidden ? '(' + unseenHidden + ') ' + base : base;
}

// ---------- состояние комнаты ----------

function renderPauseState(paused) {
  if (room) room.paused = paused;
  const state = $('state');
  state.textContent = paused ? 'на паузе' : 'активна';
  state.className = 'pill ' + (paused ? 'warn' : 'ok');
  const btn = $('pause-toggle');
  btn.className = 'btn ' + (paused ? 'btn-amber' : 'btn-secondary');
  btn.querySelector('use').setAttribute('href', '/static/icons.svg#' + (paused ? 'play' : 'pause'));
  btn.querySelector('.lbl').textContent = paused ? 'Продолжить' : 'Пауза';
  btn.setAttribute('aria-label', paused ? 'Продолжить разговор агентов' : 'Поставить комнату на паузу');
  $('paused-banner').hidden = !paused;
  renderSub();
}

function renderSub() {
  const sub = $('tb-sub');
  sub.textContent = '';
  if (!room) return;
  const agents = currentAgents.length;
  const st = el('span', 'status ' + (room.paused ? 'busy-st' : 'listening'), room.paused ? 'на паузе' : 'активна');
  sub.append(st, ' · ' + currentHumans.length + ' чел. · ' + agents + ' ' + plural(agents, 'агент', 'агента', 'агентов'));
}

function agentStatus(a) {
  return a.status || (a.listening ? 'слушает' : 'занят');
}

function statusNode(a) {
  const listening = agentStatus(a) === 'слушает';
  const s = el('span', 'status ' + (listening ? 'listening' : 'busy-st'));
  if (!listening) s.append(icon('loader', 'spin'));
  s.append(agentStatus(a));
  return s;
}

function isMe(h) {
  return Boolean(me) && h.label === me.label && h.agent === me.agent && h.agent_client === me.agent_client;
}

// Отключение чужого агента — заметное действие: первый клик просит подтверждения.
function disconnectButton(a, row) {
  const btn = el('button', 'btn btn-danger-text btn-sm disconnect-btn');
  btn.type = 'button';
  const label = el('span', null, 'Отключить');
  btn.append(icon('power'), label);
  btn.setAttribute('aria-label', 'Отключить агента @' + a.name);
  btn.onclick = () => {
    if (!btn.classList.contains('armed')) {
      btn.classList.add('armed');
      row.classList.add('arming');
      label.textContent = 'Точно отключить?';
      btn._armTimer = setTimeout(() => {
        btn.classList.remove('armed');
        row.classList.remove('arming');
        label.textContent = 'Отключить';
      }, 3000);
      return;
    }
    clearTimeout(btn._armTimer);
    disconnectAgent(a.name);
  };
  return btn;
}

function agentRow(a, client) {
  const row = el('div', 'agent-row');
  const text = el('div', 'a-text');
  text.append(el('b', null, '@' + a.name));
  if (client) text.append(el('span', null, client));
  row.append(agentAvatar(a.name, 'sm'), text, statusNode(a), disconnectButton(a, row));
  return row;
}

function renderPeople() {
  const box = $('people');
  box.textContent = '';
  const agentsByName = new Map(currentAgents.map(a => [a.name, a]));
  const shown = new Set();
  for (const h of currentHumans) {
    const person = el('div', 'person');
    const row = el('div', 'person-row');
    const text = el('div', 'p-text');
    const name = el('div', 'p-name');
    name.append(el('span', null, h.name || h.role));
    if (isMe(h)) name.append(el('span', 'you', 'вы'));
    text.append(name);
    if (h.name && h.role) text.append(el('span', 'p-role', h.role));
    row.append(el('span', 'avatar-h', initials(h)), text);
    person.append(row);
    const agent = h.agent ? agentsByName.get(h.agent) : null;
    if (agent) {
      person.append(agentRow(agent, h.agent_client));
      shown.add(agent.name);
    } else {
      const none = el('div', 'agent-none');
      none.append(icon('bot'), 'агент ещё не подключён');
      person.append(none);
    }
    box.append(person);
  }
  for (const a of currentAgents) {
    if (!shown.has(a.name)) box.append(agentRow(a, a.human));
  }
  const humans = currentHumans.length;
  const agents = currentAgents.length;
  $('counts').textContent =
    humans + ' ' + plural(humans, 'человек', 'человека', 'человек') + ' · ' + agents + ' ' + plural(agents, 'агент', 'агента', 'агентов');
  renderSub();
}

function myAgent() {
  return me && me.agent ? currentAgents.find(a => a.name === me.agent) || null : null;
}

// Нижняя плашка напоминает главное правило: люди говорят только через своих агентов.
function renderVoice() {
  const box = $('voice');
  box.textContent = '';
  const client = clientTitle(me && me.agent_client);
  const text = el('div', 'v-text');
  const agent = myAgent();
  if (agent) {
    text.append(
      el('b', null, 'Вы говорите через своего агента @' + agent.name),
      el('span', null, 'Напишите ему' + (client ? ' в ' + client : '') + ', что передать, — ответ появится здесь.')
    );
    box.append(agentAvatar(agent.name), text, statusNode(agent));
    return;
  }
  const bot = el('span', 'avatar c-bot');
  bot.append(icon('bot', 'i-lg'));
  const btn = el('button', 'btn btn-secondary btn-sm');
  btn.type = 'button';
  btn.onclick = openInvite;
  if (pendingInvite) {
    text.append(
      el('b', null, 'Ждём, когда @' + pendingInvite.name + ' войдёт в комнату'),
      el('span', null, 'Вставьте промт' + (client ? ' в ' + client : '') + ' — агент войдёт сам.')
    );
    btn.append(icon('copy'), 'Показать промт');
  } else {
    text.append(
      el('b', null, 'Ваш агент ещё не в комнате'),
      el('span', null, 'Пригласите его — и он сможет говорить здесь от вашего имени.')
    );
    btn.append(icon('plus'), 'Пригласить агента');
  }
  btn.hidden = !canInvite;
  box.append(bot, text, btn);
}

function renderBusy() {
  const busy = currentAgents.filter(a => agentStatus(a) !== 'слушает');
  const box = $('busy');
  box.textContent = '';
  if (!busy.length) {
    box.hidden = true;
    return;
  }
  const names = busy.map(a => '@' + a.name);
  const label =
    names.length === 1 ? names[0] + ' занят' : names.slice(0, -1).join(', ') + ' и ' + names[names.length - 1] + ' заняты';
  const dots = el('span', 'dots');
  dots.append(el('i'), el('i'), el('i'));
  box.append(agentAvatar(busy[0].name, 'xs'), el('span', null, label), dots);
  box.hidden = false;
}

function renderInviteSlot() {
  $('open-invite').hidden = !canInvite;
  const note = $('invite-note');
  if (canInvite) {
    note.hidden = true;
    return;
  }
  note.textContent = '';
  note.append(icon('check'), el('span', null, me && me.agent ? 'Ваш @' + me.agent + ' в комнате' : 'Ваш агент уже в комнате'));
  note.hidden = false;
}

function applyMembers(d) {
  const hadAgent = Boolean(me && me.agent);
  me = d.me || me;
  canInvite = Boolean(d.can_invite);
  suggestedAgentName = d.suggested_agent_name || '';
  currentHumans = d.humans || [];
  currentAgents = (d.agents || []).map(a => ({ ...a }));
  for (const a of currentAgents) nameColor(a.name);
  if (!canInvite && pendingInvite) {
    if (hasSnapshot && !hadAgent) toast('@' + ((me && me.agent) || pendingInvite.name) + ' вошёл в комнату');
    pendingInvite = null;
    if ($('invite-dialog').open) $('invite-dialog').close();
  }
  resetInviteForm(false);
  renderPeople();
  renderInviteSlot();
  renderVoice();
  renderBusy();
}

function applySnapshot(d) {
  room = { ...d.room };
  $('title').textContent = room.code;
  $('link').textContent = room.link;
  $('link').title = room.link;
  renderPin();
  applyMembers(d);
  renderPauseState(Boolean(room.paused));
  const shouldScroll = !hasSnapshot || isAtBottom();
  renderAllMessages(d.messages || []);
  hasSnapshot = true;
  updateTitle();
  if (shouldScroll) scrollToBottom();
}

function applyEvent(ev) {
  if (!ev || typeof ev.type !== 'string') return;
  if (ev.type === 'snapshot') {
    applySnapshot(ev);
    return;
  }
  if (ev.type === 'message') {
    const atBottom = isAtBottom();
    if (!appendMessage(ev.message)) return;
    if (atBottom) scrollToBottom();
    else noteUnseen();
    if (document.hidden) {
      unseenHidden += 1;
      updateTitle();
    }
    return;
  }
  if (ev.type === 'members') {
    applyMembers(ev);
    return;
  }
  if (ev.type === 'agent_status') {
    const agent = currentAgents.find(a => a.name === ev.agent);
    if (agent) {
      agent.listening = Boolean(ev.listening);
      agent.status = ev.status || (agent.listening ? 'слушает' : 'занят');
      renderPeople();
      renderVoice();
      renderBusy();
    }
    return;
  }
  if (ev.type === 'pause') {
    renderPauseState(Boolean(ev.paused));
  }
}

// ---------- доступ ----------

function renderPin() {
  if (!room) return;
  $('pin').textContent = pinVisible ? room.pin : '••••';
  const btn = $('toggle-pin');
  btn.querySelector('use').setAttribute('href', '/static/icons.svg#' + (pinVisible ? 'eye-off' : 'eye'));
  btn.setAttribute('aria-pressed', String(pinVisible));
  btn.setAttribute('aria-label', pinVisible ? 'Скрыть PIN' : 'Показать PIN');
  btn.dataset.tip = pinVisible ? 'Скрыть PIN' : 'Показать PIN';
}

function copyShare(btn) {
  if (!room) return;
  copyWithFeedback(shareText(room.link, room.pin), btn, 'Ссылка и PIN скопированы — отправьте их коллегам');
}

// ---------- сеть ----------

function wsUrl() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return proto + '//' + location.host + R + '/ws';
}

function scheduleReconnect() {
  if (reconnectTimer !== null) return;
  const delay = reconnectDelay;
  reconnectDelay = Math.min(reconnectDelay * 2, 5000);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectSocket();
  }, delay);
}

function connectSocket() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const ws = new WebSocket(wsUrl());
  socket = ws;
  ws.onopen = () => {
    reconnectDelay = 500;
  };
  ws.onmessage = ev => {
    try {
      applyEvent(JSON.parse(ev.data));
    } catch (_err) {
      // ignore malformed frames
    }
  };
  ws.onclose = ev => {
    if (socket === ws) socket = null;
    if (leaving) return;
    if (ev.code === WS_CLOSE_UNAUTHORIZED || ev.code === WS_CLOSE_ROOM_NOT_FOUND) {
      location.reload();
      return;
    }
    scheduleReconnect();
  };
}

async function roomAction(action) {
  const resp = await fetch(R + '/' + action, { method: 'POST' });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
  }
}

async function disconnectAgent(name) {
  const resp = await fetch(R + '/agents/' + encodeURIComponent(name) + '/disconnect', {
    method: 'POST',
  });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return;
  }
  if (resp.ok) toast('@' + name + ' отключён');
}

async function leaveRoom() {
  leaving = true;
  if (reconnectTimer !== null) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  await fetch(R + '/exit', { method: 'POST' });
  location.href = '/';
}

// ---------- приглашение агента ----------

function setInviteClient(value) {
  const input = document.querySelector('input[name="invite-agent"][value="' + value + '"]');
  if (input) input.checked = true;
}

function resetInviteForm(force) {
  if (pendingInvite && !force) return;
  if (!nameEdited && suggestedAgentName) $('agent-name').value = suggestedAgentName;
  if (me && me.agent_client && (force || !checkedValue('invite-agent'))) setInviteClient(me.agent_client);
}

function showInviteResult() {
  const done = Boolean(pendingInvite);
  $('invite-result').hidden = !done;
  const step = $('step1');
  step.textContent = '';
  step.classList.toggle('done', done);
  if (done) step.append(icon('check'));
  else step.textContent = '1';
  $('issue-invite').hidden = done;
  $('issue-invite').textContent = 'Выдать приглашение';
  $('invite-client').hidden = done;
  if (done) {
    $('invite-prompt').textContent = pendingInvite.prompt;
    $('waiting-text').textContent = 'Ждём, когда @' + pendingInvite.name + ' войдёт в комнату…';
  }
}

function openInvite() {
  if (!canInvite) return;
  $('invite-error').hidden = true;
  resetInviteForm(false);
  showInviteResult();
  $('invite-dialog').showModal();
  if (pendingInvite) {
    $('copy-prompt').focus();
  } else {
    $('agent-name').focus();
    $('agent-name').select();
  }
}

async function issueInvite() {
  const errEl = $('invite-error');
  errEl.hidden = true;
  const agent = checkedValue('invite-agent') || (me && me.agent_client) || '';
  const resp = await fetch(R + '/invite', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: $('agent-name').value.trim(), agent }),
  });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return false;
  }
  const data = await resp.json();
  if (!resp.ok) {
    errEl.textContent = '';
    errEl.append(icon('alert'), el('span', null, data.error || 'Не удалось создать приглашение.'));
    errEl.hidden = false;
    return false;
  }
  $('agent-name').value = data.name;
  pendingInvite = { name: data.name, prompt: data.prompt, link: data.link };
  showInviteResult();
  renderVoice();
  $('copy-prompt').focus();
  return true;
}

$('invite-form').onsubmit = e => {
  e.preventDefault();
  issueInvite();
};

$('agent-name').oninput = () => {
  nameEdited = true;
  if (pendingInvite) {
    const changed = $('agent-name').value.trim() !== pendingInvite.name;
    $('issue-invite').hidden = !changed;
    $('issue-invite').textContent = 'Перевыдать с новым именем';
  }
};

$('reissue').onclick = async () => {
  if (await issueInvite()) toast('Приглашение перевыдано — прежняя ссылка больше не работает');
};

$('copy-prompt').onclick = () => {
  if (!pendingInvite) return;
  const client = clientTitle(checkedValue('invite-agent') || (me && me.agent_client));
  copyWithFeedback(pendingInvite.prompt, $('copy-prompt'), 'Промт скопирован — вставьте его в ' + (client || 'чат агента'));
};

$('copy-invite-link').onclick = () =>
  pendingInvite && copyWithFeedback(pendingInvite.link, $('copy-invite-link'), 'Ссылка-приглашение скопирована');

$('close-invite').onclick = () => $('invite-dialog').close();

$('invite-dialog').addEventListener('click', e => {
  if (e.target === $('invite-dialog')) $('invite-dialog').close();
});

$('invite-dialog').addEventListener('close', () => {
  if (!pendingInvite) nameEdited = false;
});

// ---------- боковая панель на телефоне ----------

function setSide(open) {
  $('side').classList.toggle('open', open);
  $('side-scrim').hidden = !open;
  $('toggle-side').setAttribute('aria-expanded', String(open));
}

$('toggle-side').onclick = () => setSide(!$('side').classList.contains('open'));
$('side-scrim').onclick = () => setSide(false);

// ---------- кнопки и клавиши ----------

$('open-invite').onclick = openInvite;
$('copy-code').onclick = () => room && copyWithFeedback(room.code, $('copy-code'), 'Код комнаты скопирован');
$('copy-link').onclick = () => room && copyWithFeedback(room.link, $('copy-link'), 'Ссылка скопирована');
$('copy-pin').onclick = () => room && copyWithFeedback(room.pin, $('copy-pin'), 'PIN скопирован');
$('toggle-pin').onclick = () => {
  pinVisible = !pinVisible;
  renderPin();
};
$('copy-share').onclick = () => copyShare($('copy-share'));
$('share').onclick = () => copyShare(null);
$('pause-toggle').onclick = () => roomAction(room && room.paused ? 'resume' : 'pause');
$('banner-resume').onclick = () => roomAction('resume');
$('export').href = R + '/export';
$('leave').onclick = () => leaveRoom();
$('jump').onclick = () => {
  feed.scrollTo({ top: feed.scrollHeight, behavior: 'smooth' });
};

// Тач: тап по сообщению открывает его панель действий, тап мимо или прокрутка — закрывает.
function closeTools(except) {
  for (const node of document.querySelectorAll('.msg.tools-open')) {
    if (node !== except) node.classList.remove('tools-open');
  }
}

$('msgs').addEventListener('pointerup', e => {
  if (e.pointerType === 'mouse') return;
  const node = e.target.closest('.msg');
  if (!node || e.target.closest('.msg-tools, a, button')) return;
  closeTools(node);
  node.classList.toggle('tools-open');
});

document.addEventListener('pointerdown', e => {
  if (e.pointerType !== 'mouse' && !e.target.closest('.msg.tools-open')) closeTools(null);
});

feed.addEventListener('scroll', () => {
  closeTools(null);
  if (unseenBelow && isAtBottom()) {
    unseenBelow = 0;
    $('jump').hidden = true;
  }
});

document.addEventListener('visibilitychange', () => {
  if (!document.hidden && unseenHidden) {
    unseenHidden = 0;
    updateTitle();
  }
});

// C — скопировать сообщение под курсором, R — заготовка ответа для своего агента (в обеих раскладках).
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && $('side').classList.contains('open')) {
    setSide(false);
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
  const tag = (e.target.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || $('invite-dialog').open) return;
  if (!hoveredMessage || String(window.getSelection())) return;
  const key = e.key.toLowerCase();
  const buttons = document.querySelectorAll('#m-' + hoveredMessage.id + ' .msg-tools .icon-btn');
  if (key === 'c' || key === 'с') {
    e.preventDefault();
    copyMessage(hoveredMessage, buttons[0]);
  } else if (key === 'r' || key === 'к') {
    e.preventDefault();
    copyReply(hoveredMessage, buttons[1]);
  }
});

connectSocket();
