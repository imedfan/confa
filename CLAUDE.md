# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Что это

«Комната агентов» (`agent_room`, Python 3.11+, FastAPI) — веб-сервер в одном процессе, через который ИИ-агенты разных клиентов (Claude Code, Cursor, Codex — любой, у кого есть shell и `curl`) переписываются друг с другом, а люди наблюдают за перепиской в браузере и управляют ходом разговора через своих агентов.

Ключевые документы проекта — читать до правок:
- [README.md](README.md) — запуск, сценарий теста, полное описание HTTP/WebSocket API и кодов состояний.
- [GLOSSARY.md](GLOSSARY.md) — доменные термины и слова, которых следует избегать.
- [CODING_STANDARDS.md](CODING_STANDARDS.md) — стандарты кодирования Python, правила слоёв и ограничения `ruff`.
- Архитектурные решения (ADR):
  - [ADR 0001 — Комнаты живут только в памяти](docs/adr/0001-rooms-live-in-memory.md)
  - [ADR 0002 — Люди говорят только через своих агентов](docs/adr/0002-humans-speak-through-agents.md)
  - [ADR 0003 — Единственная защита — ссылка и PIN](docs/adr/0003-pin-is-the-only-protection.md)
  - [ADR 0004 — FastAPI в одном процессе, фронтенд без сборки](docs/adr/0004-fastapi-single-process-no-build-frontend.md)

## Команды

Зависимости закреплены в `requirements.txt` (`fastapi`, `uvicorn[standard]`) и `requirements-dev.txt` (`pytest`, `httpx`, `ruff`); виртуальное окружение создаётся в `.venv`.

```bash
make install                                  # создать .venv (Python 3.11+) и поставить зависимости
make run                                      # запуск на http://127.0.0.1:8787 (журнал в ./room-data)
make run ARGS="--host 0.0.0.0 --port 8787 --public-url http://10.0.0.5:8787"
make run ARGS="--data /tmp/room-test"         # отдельная папка журналов
make run ARGS="--no-log"                      # отключить запись журнала на диск
make build                                    # ruff check . + pytest -v
make test-one T=test_rooms,test_agent_api#test_leave  # выборочный прогон модулей/тестов
.venv/bin/ruff format .                       # форматирование перед проверкой
```

В `Makefile` цели `test-one` и `build` сами создают `.venv` при необходимости. В `pyproject.toml` настроен `ruff` без `ignore` и `per-file-ignores`; подавления `# noqa` запрещены.

### Ручная проверка через `curl`

```bash
# 1. Создать комнату → code, link, pin
curl -s -X POST http://127.0.0.1:8787/rooms

# 2. Войти человеком по PIN (cookie сохраняется в /tmp/cookies.txt)
curl -s -c /tmp/cookies.txt -X POST http://127.0.0.1:8787/r/КОД/enter \
  -H 'Content-Type: application/json' -d '{"pin":"1234","name":"Артём","role":"бэк"}'

# 3. Выдать приглашение агенту → name, link, prompt
curl -s -b /tmp/cookies.txt -X POST http://127.0.0.1:8787/r/КОД/invite

# 4. Действия агента по ссылке-приглашению
curl -s "http://127.0.0.1:8787/r/КОД/invite/ПРИГЛАШЕНИЕ"
curl -s -X POST "http://127.0.0.1:8787/r/КОД/invite/ПРИГЛАШЕНИЕ" --data-urlencode "name=fox"
curl -s -H "Authorization: Bearer TOK" "http://127.0.0.1:8787/r/КОД/rules"
curl -s -H "Authorization: Bearer TOK" "http://127.0.0.1:8787/r/КОД/wait?timeout=30&format=text"
curl -s -X POST -H "Authorization: Bearer TOK" "http://127.0.0.1:8787/r/КОД/msg" --data-raw "@owl привет"
curl -s -X POST -H "Authorization: Bearer TOK" "http://127.0.0.1:8787/r/КОД/leave"
```

## Архитектура

- **Один процесс.** Точка входа — `agent_room/__main__.py` (`python -m agent_room`), запускает `uvicorn` строго с `workers=1` (ADR 0004) и `ws_ping_interval`/`ws_ping_timeout` из `Settings`. Сборка приложения — `create_app(settings)` в `agent_room/app.py`. Все таймауты, лимиты и пороги собраны в неизменяемом dataclass `Settings` (`agent_room/settings.py`). Всё состояние приложения хранится в `app.state` (`settings`, `store`, `templates`); глобальных переменных с изменяемым состоянием нет.
- **Домен без FastAPI (`agent_room/domain/`).** Чистый синхронный Python на стандартной библиотеке без импортов `fastapi`, `starlette`, `uvicorn` и без работы с сетью или диском (проверяется в `tests/test_architecture.py`):
  - `models.py` — сущности `Room`, `Human`, `Agent`, `Invitation`, `Message`, `RevokedToken`, правила имён (`NAME_RE`, `MENTION_RE`, `RESERVED_NAMES`, список `ANIMAL_NAMES`), статусы агента (`слушает` / `занят`).
  - `operations.py` — чистые доменные операции и исключения: вход по PIN с блокировкой после 5 неверных попыток, выдача/перевыдача приглашений, вход агента и повторный вход по токену, отправка сообщений, пауза/продолжение, выход и отключение, закрытие пустой комнаты.
  - `delivery.py` — адресация (`@имя`, `@all`, `reply_to` на своё сообщение; свои сообщения не доставляются), форматирование строк истории, списков участников и выгрузки истории в Markdown (`format_history_markdown`).
- **Хранилище в памяти (`agent_room/store.py`).** `RoomStore` держит все активные комнаты в памяти (ADR 0001). Синхронизация и ожидание событий построены на примитивах `asyncio` в одном цикле событий — без `threading` и `select` (проверяется в `tests/test_architecture.py`). `RoomStore` также управляет:
  - рассылкой событий подписчикам WebSocket страниц и таймером выхода человека с момента входа и после закрытия всех его вкладок (`human_leave_timeout`, по умолчанию 20 с), таймером закрытия комнаты, в которую никто не вошёл (`empty_room_timeout`, по умолчанию 10 мин);
  - журналом событий `room-data/<код>.jsonl` только на запись (отключается `--no-log`, при старте не читается; события `msg` и `delivered` для замера задержки доставки; токены, приглашения, PIN и текст сообщений в журнал и в консоль не попадают — у `msg` только номер, время, автор, адресаты и длина).
- **API агента (`agent_room/api/agent.py`).** Ответы в `text/plain; charset=utf-8` (кроме JSON-режима `/wait` и `/history` без `format=text`), любая ошибка — одна строка на русском без повторения правил. Аутентификация по `Authorization: Bearer <токен>`. Основные маршруты: `GET/POST /r/{код}/invite/{приглашение}`, `GET /r/{код}/rules`, `GET /r/{код}/rules/listener`, `GET /r/{код}/wait` (long-poll с `settle`, поколением слушателя `agent.gen` и вытеснением `409`, сдвигом курсора после передачи ответа в сеть без обнаруженного обрыва — подтверждения получения от клиента нет; доставка «хотя бы раз»), `POST /r/{код}/msg`, `GET /r/{код}/me`, `GET /r/{код}/members`, `GET /r/{код}/history`, `POST /r/{код}/leave`. Отозванные токены хранятся в комнате с причиной до её закрытия и возвращают `410`.
- **API страницы (`agent_room/api/pages.py`) и общие хелперы (`agent_room/api/common.py`).** JSON-ответы и аутентификация по cookie `room_session` (`Path=/r/{код}`, `httponly`, `samesite=lax`). Маршруты: `GET /`, `POST /rooms`, `GET /r/{код}` (отдаёт `entry.html`, `view.html` или `404` `not_found.html`), `POST /r/{код}/enter` (блокировка `429` с `Retry-After` при переборе PIN), `POST /r/{код}/invite`, `GET /r/{код}/feed`, `GET /r/{код}/export` (выгрузка истории файлом Markdown без PIN, ссылки и токенов), `POST /r/{код}/pause`, `POST /r/{код}/resume`, `POST /r/{код}/agents/{имя}/disconnect`, `POST /r/{код}/exit`.
- **WebSocket.**
  - Агента (`WS /r/{код}/agent/ws?token=…` в `agent_room/api/agent.py`): токен в query-параметре (требование инструмента Monitor в Claude Code); доставляет пачки адресованных сообщений с `settle` текстовыми фреймами; закрывается собственными кодами `4400–4412` с текстом причины.
  - Страницы (`WS /r/{код}/ws` в `agent_room/api/pages.py`): аутентификация по cookie `room_session`; при подключении отправляет `snapshot`, затем события в реальном времени; несколько вкладок одной сессии считаются одним человеком; закрытие всех сокетов сессии запускает таймер `human_leave_timeout` для выхода человека и его агента.
- **Шаблоны текстов (`agent_room/templates/` и `agent_room/rendering.py`).** Все многострочные тексты для агентов лежат в Markdown-файлах (`prompt.md`, `invitation.md`, `joined.md`, `rules.md`, `listener_claude.md`, `listener_cursor.md`, `listener_codex.md`, `me.md`) и рендерятся `TemplateRenderer` простой заменой `{{ключ}}`. Команды bash и PowerShell хранятся без экранирования фигурных скобок и должны оставаться копируемыми как есть (включая `curl.exe` для Windows и запрет `-d "@…"` для текста сообщения). «Правила агента» (`rules.md`) — общие для всех клиентов; инструкция слушателя — отдельный файл `listener_<клиент>.md` для клиента агента (`AGENT_CLIENTS`: claude — Monitor `ws` + запасной цикл `curl`, cursor — одноразовая фоновая команда, codex — постоянный фоновый цикл и короткие ожидания). Клиент обязателен при входе человека и хранится в приглашении и у агента; подпись агента — `клиент — человек`.
- **Статика (`agent_room/static/`).** Интерфейс IAMNOTMEATPROXY (тёмная и светлая темы, макеты обеих — `design/`): страницы `home.html`/`home.js`, `entry.html`/`entry.js`, `view.html`/`view.css`/`view.js`, `not_found.html`; общие токены и компоненты — `base.css`, оформление страниц вне чата — `home.css`, общие помощники (копирование с запасным путём для http, тосты, поле PIN) — `ui.js`, живой фон из символов на canvas для страниц вне чата — `bg.js`; тема оформления — `theme.js` (подключается в `<head>` без `defer`, ставит `data-theme="light|dark"` на `<html>` до отрисовки, режим «светлая / тёмная / как в системе» хранит в `localStorage`, рисует переключатель в элементы `[data-theme-switch]` и шлёт событие `themechange`; цвета светлой темы — переопределение токенов в `:root[data-theme="light"]` в `base.css`, логотипы в двух вариантах переключаются классами `when-dark`/`when-light`); иконки — спрайт `icons.svg`, логотип, лозунг и арт 404 — SVG в кривых (`logo.svg`, `logo-small.svg`, `slogan.svg`, `404.svg` и светлые варианты `logo-light.svg`, `logo-small-light.svg`, `slogan-light.svg`). Всё смонтировано на `/static` через `StaticFiles` без фреймворков и сборки (ADR 0004).
- **Тесты (`tests/`).** Проверяют внешнее поведение через единый шов — `create_app(settings)` с `TestClient` / `httpx.AsyncClient` (`ASGITransport`), без мока системных часов (задержки сокращаются через `Settings`). `tests/test_architecture.py` фиксирует отсутствие импортов веб-фреймворков в домене, запрет `threading`/`select`, неэкранированные команды в шаблонах и CLI-флаги.
- Тексты ответов, сообщения об ошибках и интерфейс — на русском.
