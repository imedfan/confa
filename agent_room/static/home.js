let createdRoom = null;

function showError(id, message) {
  const box = $(id);
  box.textContent = '';
  box.append(icon('alert'), el('span', null, message));
  box.hidden = false;
}

async function createRoom() {
  $('create-error').hidden = true;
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
    $('room-link').title = data.link;
    $('room-pin').textContent = 'PIN ' + data.pin;
    document.querySelectorAll('.pin-static .digit').forEach((d, i) => {
      d.textContent = data.pin[i] || '';
    });
    $('create-section').hidden = true;
    $('steps').hidden = true;
    $('created-section').hidden = false;
    $('corner-logo').hidden = false;
    document.title = 'Комната ' + data.code + ' — IAMNOTMEATPROXY';
    $('creator-name').focus();
  } catch (err) {
    showError('create-error', err.message || 'Ошибка сети.');
    $('create-btn').disabled = false;
  }
}

$('create-btn').onclick = createRoom;

$('copy-link').onclick = () => createdRoom && copyWithFeedback(createdRoom.link, $('copy-link'));
$('copy-pin').onclick = () => createdRoom && copyWithFeedback(createdRoom.pin, $('copy-pin'), 'PIN скопирован');
$('copy-code').onclick = () =>
  createdRoom && copyWithFeedback(createdRoom.code, $('copy-code'), 'Код комнаты скопирован');
$('copy-share').onclick = () =>
  createdRoom &&
  copyWithFeedback(
    shareText(createdRoom.link, createdRoom.pin),
    $('copy-share'),
    'Ссылка и PIN скопированы — отправьте их коллегам'
  );

$('creator-enter-form').onsubmit = async e => {
  e.preventDefault();
  if (!createdRoom) return;
  $('enter-error').hidden = true;
  const name = $('creator-name').value;
  const role = $('creator-role').value;
  const agent = checkedValue('agent');
  if (!agent) {
    showError('enter-error', 'Выберите клиента вашего агента.');
    return;
  }
  const submit = e.target.querySelector('button[type="submit"]');
  submit.disabled = true;
  try {
    const resp = await fetch('/r/' + encodeURIComponent(createdRoom.code) + '/enter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin: createdRoom.pin, name, role, agent }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      showError('enter-error', data.error || 'Не удалось войти в комнату.');
      submit.disabled = false;
      return;
    }
    location.href = '/r/' + encodeURIComponent(createdRoom.code);
  } catch (_err) {
    showError('enter-error', 'Ошибка соединения.');
    submit.disabled = false;
  }
};

// «Создать новую комнату» со страницы «комнаты нет» ведёт сюда с #create.
function createFromHash() {
  if (location.hash !== '#create') return;
  history.replaceState(null, '', '/');
  if (!createdRoom) createRoom();
}

window.addEventListener('hashchange', createFromHash);
createFromHash();
