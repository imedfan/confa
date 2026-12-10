const $ = id => document.getElementById(id);

let createdRoom = null;

$('create-btn').onclick = async () => {
  const errEl = $('create-error');
  errEl.hidden = true;
  $('create-btn').disabled = true;
  try {
    const resp = await fetch('/rooms', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || 'Не удалось создать комнату.');
    }
    createdRoom = data;
    $('room-code').textContent = data.code;
    $('room-link').textContent = data.link;
    $('room-pin').textContent = data.pin;
    $('create-section').hidden = true;
    $('created-section').hidden = false;
    $('creator-name').focus();
  } catch (err) {
    errEl.textContent = err.message || 'Ошибка сети.';
    errEl.hidden = false;
    $('create-btn').disabled = false;
  }
};

$('copy-link').onclick = async () => {
  if (!createdRoom) return;
  try {
    await navigator.clipboard.writeText(createdRoom.link);
    $('copy-link').textContent = 'Скопировано';
    setTimeout(() => {
      $('copy-link').textContent = 'Копировать';
    }, 1500);
  } catch (_err) {
    // clipboard unavailable in insecure context
  }
};

$('creator-enter-form').onsubmit = async e => {
  e.preventDefault();
  if (!createdRoom) return;
  const errEl = $('enter-error');
  errEl.hidden = true;
  const name = $('creator-name').value;
  const role = $('creator-role').value;
  const agent = $('creator-agent-client').value;
  try {
    const resp = await fetch('/r/' + encodeURIComponent(createdRoom.code) + '/enter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin: createdRoom.pin, name, role, agent }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      errEl.textContent = data.error || 'Не удалось войти в комнату.';
      errEl.hidden = false;
      return;
    }
    location.href = '/r/' + encodeURIComponent(createdRoom.code);
  } catch (_err) {
    errEl.textContent = 'Ошибка соединения.';
    errEl.hidden = false;
  }
};
