const R = location.pathname.replace(/\/$/, '');
const WS_CLOSE_UNAUTHORIZED = 4401;
const WS_CLOSE_ROOM_NOT_FOUND = 4404;

let lastMessageId = 0;
let hasSnapshot = false;
let suggestedAgentName = '';
let nameEdited = false;
let currentAgents = [];
let socket = null;
let reconnectTimer = null;
let reconnectDelay = 500;
let leaving = false;

const $ = id => document.getElementById(id);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function withMentions(text) {
  const f = document.createDocumentFragment();
  const re = /@[a-z0-9][a-z0-9_-]+/gi;
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    f.append(text.slice(last, m.index));
    f.append(el('span', 'mention', m[0]));
    last = m.index + m[0].length;
  }
  f.append(text.slice(last));
  return f;
}

function renderPauseState(paused) {
  $('state').textContent = paused ? 'на паузе' : 'активна';
  $('state').className = paused ? 'p' : '';
}

function updateInviteState(d) {
  suggestedAgentName = d.suggested_agent_name || '';
  const openBtn = $('open-invite');
  const note = $('invite-note');
  if (!d.can_invite) {
    openBtn.disabled = true;
    note.textContent = d.me && d.me.agent ? 'Ваш агент @' + d.me.agent + ' уже в комнате.' : 'Ваш агент уже в комнате.';
    note.hidden = false;
    $('invite-form').hidden = true;
    $('invite-result').hidden = true;
    $('issue-invite').textContent = 'Выдать приглашение';
    nameEdited = false;
  } else {
    openBtn.disabled = false;
    note.hidden = true;
    if (!$('invite-form').hidden && !nameEdited && suggestedAgentName) {
      $('agent-name').value = suggestedAgentName;
    }
  }
  if (d.me && d.me.agent_client && !$('invite-agent-client').value) {
    $('invite-agent-client').value = d.me.agent_client;
  }
}

function renderHumans(humans) {
  const H = $('humans');
  H.textContent = '';
  if (!humans.length) {
    H.append(el('span', 'ab', 'пока никого'));
    return;
  }
  for (const h of humans) {
    const label = h.agent ? h.label + ' · @' + h.agent : h.label;
    H.append(el('div', 'a', label));
  }
}

function renderAgents(agents) {
  currentAgents = agents.map(a => ({ ...a }));
  const A = $('agents');
  A.textContent = '';
  if (!currentAgents.length) {
    A.append(el('span', 'ab', 'пока никого'));
    return;
  }
  for (const a of currentAgents) {
    const row = el('div', 'a agent-row');
    const info = el('div', 'agent-info');
    const status = a.status || (a.listening ? 'слушает' : 'занят');
    const isListening = status === 'слушает';
    info.append(
      el('span', 'dot' + (isListening ? ' on' : '')),
      el('b', null, '@' + a.name),
      a.human ? ' — ' + a.human : '',
      el('span', 'agent-status ' + (isListening ? 'listening' : 'busy'), status)
    );
    const discBtn = el('button', 'disconnect-btn', 'Отключить');
    discBtn.type = 'button';
    discBtn.onclick = () => disconnectAgent(a.name);
    row.append(info, discBtn);
    A.append(row);
  }
}

function appendMessage(m) {
  if (!m || m.id <= lastMessageId) return false;
  const box = $('msgs');
  const t = new Date(m.ts * 1000).toLocaleTimeString();
  if (m.kind === 'system') {
    box.append(el('div', 'm sys', '#' + m.id + ' ' + t + ' · ' + m.text));
  } else {
    const c = el('div', 'm');
    const h = el('div', 'h');
    h.append('#' + m.id + ' · ' + t + ' · ', el('b', null, '@' + m.from));
    if (m.human) h.append(' — ' + m.human);
    if (m.reply_to) h.append(' ↪ ответ на #' + m.reply_to);
    const tx = el('div', 't');
    tx.append(withMentions(m.text));
    c.append(h, tx);
    box.append(c);
  }
  lastMessageId = m.id;
  return true;
}

function isAtBottom() {
  return innerHeight + scrollY >= document.body.scrollHeight - 40;
}

function applySnapshot(d) {
  const r = d.room;
  document.title = r.code;
  $('title').textContent = r.code;
  renderPauseState(r.paused);
  $('link').textContent = r.link;
  $('pin').textContent = r.pin;
  updateInviteState(d);
  renderHumans(d.humans || []);
  renderAgents(d.agents || []);

  const shouldScroll = !hasSnapshot || isAtBottom();
  $('msgs').textContent = '';
  lastMessageId = 0;
  for (const m of d.messages || []) {
    appendMessage(m);
  }
  hasSnapshot = true;
  if (shouldScroll) scrollTo(0, document.body.scrollHeight);
}

function applyEvent(ev) {
  if (!ev || typeof ev.type !== 'string') return;
  if (ev.type === 'snapshot') {
    applySnapshot(ev);
    return;
  }
  if (ev.type === 'message') {
    const atBottom = isAtBottom();
    if (appendMessage(ev.message) && atBottom) {
      scrollTo(0, document.body.scrollHeight);
    }
    return;
  }
  if (ev.type === 'members') {
    updateInviteState(ev);
    renderHumans(ev.humans || []);
    renderAgents(ev.agents || []);
    return;
  }
  if (ev.type === 'agent_status') {
    const agent = currentAgents.find(a => a.name === ev.agent);
    if (agent) {
      agent.listening = Boolean(ev.listening);
      agent.status = ev.status || (agent.listening ? 'слушает' : 'занят');
      renderAgents(currentAgents);
    }
    return;
  }
  if (ev.type === 'pause') {
    renderPauseState(Boolean(ev.paused));
  }
}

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
  }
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

$('open-invite').onclick = () => {
  if ($('open-invite').disabled) return;
  $('invite-error').hidden = true;
  $('invite-form').hidden = false;
  if (!nameEdited && suggestedAgentName) {
    $('agent-name').value = suggestedAgentName;
  }
  $('agent-name').focus();
  $('agent-name').select();
};

$('agent-name').oninput = () => {
  nameEdited = true;
};

$('close-invite').onclick = () => {
  $('invite-form').hidden = true;
  $('invite-result').hidden = true;
  $('invite-error').hidden = true;
  nameEdited = false;
};

$('invite-form').onsubmit = async e => {
  e.preventDefault();
  const errEl = $('invite-error');
  errEl.hidden = true;
  const resp = await fetch(R + '/invite', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: $('agent-name').value, agent: $('invite-agent-client').value }),
  });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return;
  }
  const data = await resp.json();
  if (!resp.ok) {
    errEl.textContent = data.error || 'Не удалось создать приглашение.';
    errEl.hidden = false;
    return;
  }
  $('agent-name').value = data.name;
  $('invite-prompt').value = data.prompt;
  $('invite-link').textContent = data.link;
  $('invite-result').hidden = false;
  $('issue-invite').textContent = 'Перевыдать приглашение';
};

$('copy-prompt').onclick = async () => {
  const promptText = $('invite-prompt').value;
  if (!promptText) return;
  try {
    await navigator.clipboard.writeText(promptText);
    $('copy-prompt').textContent = 'Скопировано';
    setTimeout(() => {
      $('copy-prompt').textContent = 'Копировать промт';
    }, 1500);
  } catch (_err) {
    // clipboard unavailable in insecure context
  }
};

$('pause').onclick = () => roomAction('pause');
$('resume').onclick = () => roomAction('resume');
$('leave').onclick = () => leaveRoom();
connectSocket();
