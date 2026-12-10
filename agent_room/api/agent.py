import asyncio
import contextlib
import json
import math
import time

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from agent_room.api.common import (
    ROOM_NOT_FOUND_TEXT,
    agent_from_request,
    get_settings,
    get_store,
    get_templates,
    json_response,
    parse_form,
    public_url,
    read_body_text,
    revoked_reason_from_request,
    text_response,
)
from agent_room.domain.delivery import (
    count_pending,
    format_members,
    format_message_line,
    pending_messages,
)
from agent_room.domain.models import (
    REVOKED_AGENT_DISCONNECTED,
    REVOKED_AGENT_LEFT,
    REVOKED_HUMAN_LEFT,
    Agent,
    Message,
    Room,
)
from agent_room.domain.operations import (
    CannotRenameAgentError,
    EmptyMessageError,
    ForeignInvitationError,
    HumanAlreadyHasAgentError,
    InvalidNameError,
    InvitationHumanMissingError,
    InvitationNotFoundError,
    InvitationReplacedError,
    InvitationUsedError,
    MessageNotFoundError,
    MessageTooLongError,
    NameTakenError,
    RoomPausedError,
    inspect_invitation,
)
from agent_room.store import (
    WS_CLOSE_AGENT_DISCONNECTED,
    WS_CLOSE_AGENT_LEFT,
    WS_CLOSE_BAD_REQUEST,
    WS_CLOSE_HUMAN_LEFT,
    WS_CLOSE_ROOM_NOT_FOUND,
    WS_CLOSE_SUPERSEDED,
    WS_CLOSE_UNAUTHORIZED,
    RoomStore,
)

router = APIRouter()

AUTH_REQUIRED_GET = (
    "Нужен заголовок Authorization: Bearer <токен>. Токен выдаётся при входе по приглашению.\n"
)
AUTH_REQUIRED_POST = "Нужен заголовок Authorization: Bearer <токен>.\n"
INVITE_NOT_FOUND_TEXT = (
    "Приглашение не найдено. Проверь ссылку или попроси у своего человека новую.\n"
)
INVITE_REPLACED_TEXT = (
    "Приглашение отменено: выдано новое. Попроси своего человека прислать новую ссылку.\n"
)
INVITE_USED_TEXT = (
    "Приглашение уже использовано. Для повторного входа передай заголовок "
    "Authorization: Bearer <токен>.\n"
)
INVITE_EXPIRED_TEXT = (
    "Приглашение больше не действует. Попроси своего человека прислать новую ссылку.\n"
)
ROOM_PAUSED_TEXT = "Комната на паузе: не пиши сюда, скажи об этом своему человеку.\n"
SUPERSEDED_TEXT = "Запущен другой слушатель этого агента; этот остановлен.\n"
WS_AUTH_REQUIRED_REASON = "Нужен действующий токен агента."
WS_CLOSE_REASON_MAX_BYTES = 123


def _truncate_ws_reason(reason: str, max_bytes: int = WS_CLOSE_REASON_MAX_BYTES) -> str:
    encoded = reason.encode("utf-8")
    if len(encoded) <= max_bytes:
        return reason
    ellipsis = "…"
    limit = max_bytes - len(ellipsis.encode("utf-8"))
    trimmed = encoded[:limit].decode("utf-8", errors="ignore").rstrip()
    return trimmed + ellipsis


def _revoked_close_code(kind: str) -> int:
    if kind == REVOKED_AGENT_LEFT:
        return WS_CLOSE_AGENT_LEFT
    if kind == REVOKED_AGENT_DISCONNECTED:
        return WS_CLOSE_AGENT_DISCONNECTED
    if kind == REVOKED_HUMAN_LEFT:
        return WS_CLOSE_HUMAN_LEFT
    return WS_CLOSE_AGENT_LEFT


def _agent_ws_termination(
    store: RoomStore,
    room: Room,
    agent: Agent,
    my_gen: int,
) -> tuple[int, str] | None:
    revoked = room.revoked_tokens.get(agent.token)
    if revoked is not None:
        return _revoked_close_code(revoked.kind), _truncate_ws_reason(revoked.reason)
    if store.get(room.code) is not room:
        return WS_CLOSE_ROOM_NOT_FOUND, _truncate_ws_reason(ROOM_NOT_FOUND_TEXT.strip())
    if agent.gen != my_gen:
        return WS_CLOSE_SUPERSEDED, _truncate_ws_reason(SUPERSEDED_TEXT.strip())
    return None


def _wait_termination(
    store: RoomStore,
    room: Room,
    agent: Agent,
    my_gen: int,
) -> tuple[int, str] | None:
    revoked = room.revoked_tokens.get(agent.token)
    if revoked is not None:
        return 410, f"{revoked.reason}\n"
    if store.get(room.code) is not room:
        return 404, ROOM_NOT_FOUND_TEXT
    if agent.gen != my_gen:
        return 409, SUPERSEDED_TEXT
    return None


class _WaitDeliveryResponse(Response):
    def __init__(
        self,
        *,
        content: str,
        media_type: str,
        request: Request,
        store: RoomStore,
        room: Room,
        agent: Agent,
        my_gen: int,
        target_cursor: int,
        message_ids: list[int],
    ) -> None:
        super().__init__(
            content=content,
            status_code=200,
            media_type=media_type,
            headers={"Cache-Control": "no-store"},
        )
        self._request = request
        self._store = store
        self._room = room
        self._agent = agent
        self._my_gen = my_gen
        self._target_cursor = target_cursor
        self._message_ids = message_ids

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            term = _wait_termination(self._store, self._room, self._agent, self._my_gen)
            if term is not None:
                fallback = text_response(term[1], status_code=term[0])
                await fallback(scope, receive, send)
                return
            if await self._request.is_disconnected():
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": self.status_code,
                    "headers": self.raw_headers,
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": self.body,
                    "more_body": True,
                }
            )
            # Uvicorn ждёт сброса буфера в начале следующего send и при обрыве молча выходит,
            # а после последнего send любой receive отвечает «отключён». Поэтому сброс буфера
            # проверяем пустой промежуточной отправкой, до финальной.
            await send({"type": "http.response.body", "body": b"", "more_body": True})
            if await self._request.is_disconnected():
                return
            await send(
                {
                    "type": "http.response.body",
                    "body": b"",
                    "more_body": False,
                }
            )
            self._store.commit_cursor(
                self._room,
                self._agent,
                self._my_gen,
                self._target_cursor,
                message_ids=self._message_ids,
                via="wait",
            )
        except ClientDisconnect:
            return
        finally:
            self._store.end_listening(self._room, self._agent)


async def _wait_ws_disconnect(websocket: WebSocket) -> None:
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
    except WebSocketDisconnect:
        return


async def _deliver_agent_ws(
    websocket: WebSocket,
    store: RoomStore,
    room: Room,
    agent: Agent,
    my_gen: int,
    *,
    settle: float,
    settle_cap_multiplier: float,
) -> None:
    events = store.events(room.code)
    try:
        while True:
            ver = events.version
            term = _agent_ws_termination(store, room, agent, my_gen)
            if term is not None:
                await websocket.close(code=term[0], reason=term[1])
                return

            batch = pending_messages(room, agent)
            if not batch:
                await events.wait_change(ver)
                continue

            if settle > 0:
                cap = time.monotonic() + settle * settle_cap_multiplier
                seen = len(room.messages)
                quiet_until = time.monotonic() + settle
                while True:
                    settle_ver = events.version
                    term = _agent_ws_termination(store, room, agent, my_gen)
                    if term is not None:
                        await websocket.close(code=term[0], reason=term[1])
                        return
                    if len(room.messages) != seen:
                        seen = len(room.messages)
                        quiet_until = time.monotonic() + settle
                    end = min(quiet_until, cap)
                    now = time.monotonic()
                    if now >= end:
                        break
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(end - now):
                            await events.wait_change(settle_ver)

            term = _agent_ws_termination(store, room, agent, my_gen)
            if term is not None:
                await websocket.close(code=term[0], reason=term[1])
                return

            target_cursor = len(room.messages)
            batch = pending_messages(room, agent)
            if batch:
                payload = "\n".join(format_message_line(room, msg) for msg in batch)
                await websocket.send_text(payload)
                store.commit_cursor(
                    room,
                    agent,
                    my_gen,
                    target_cursor,
                    message_ids=[msg.id for msg in batch],
                    via="ws",
                )
    except (WebSocketDisconnect, RuntimeError):
        return


def _resolve_agent(
    request: Request,
    room: Room,
    *,
    auth_required_text: str = AUTH_REQUIRED_GET,
) -> tuple[Agent | None, Response | None]:
    agent = agent_from_request(request, room)
    if agent is not None:
        return agent, None
    reason = revoked_reason_from_request(request, room)
    if reason is not None:
        return None, text_response(f"{reason}\n", status_code=410)
    return None, text_response(auth_required_text, status_code=401)


@router.get("/r/{room_code}/invite/{invite_code}")
async def get_invitation(room_code: str, invite_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    try:
        invitation, human = inspect_invitation(room, invite_code)
    except InvitationNotFoundError:
        return text_response(INVITE_NOT_FOUND_TEXT, status_code=404)
    except InvitationReplacedError:
        return text_response(INVITE_REPLACED_TEXT, status_code=410)
    except InvitationUsedError:
        return text_response(INVITE_USED_TEXT, status_code=410)
    except InvitationHumanMissingError:
        return text_response(INVITE_EXPIRED_TEXT, status_code=410)
    settings = get_settings(request)
    templates = get_templates(request)
    invite_link = f"{public_url(request, settings)}/r/{room.code}/invite/{invitation.code}"
    return text_response(
        templates.render_invitation(
            room,
            human,
            invitation,
            invite_link,
            min_name_length=settings.min_agent_name_length,
            max_name_length=settings.max_agent_name_length,
        )
    )


@router.post("/r/{room_code}/invite/{invite_code}")
async def accept_invitation(room_code: str, invite_code: str, request: Request) -> Response:
    content_type = request.headers.get("content-type") or ""
    body_text = await read_body_text(request)
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    settings = get_settings(request)
    templates = get_templates(request)
    form = parse_form(body_text, content_type)
    revoked_reason = revoked_reason_from_request(request, room)
    if revoked_reason is not None:
        return text_response(f"{revoked_reason}\n", status_code=410)
    current_agent = agent_from_request(request, room)
    try:
        result = store.join_by_invitation(
            room,
            invite_code=invite_code,
            raw_name=form.get("name") or "",
            current_agent=current_agent,
            min_name_length=settings.min_agent_name_length,
            max_name_length=settings.max_agent_name_length,
        )
    except InvitationNotFoundError:
        return text_response(INVITE_NOT_FOUND_TEXT, status_code=404)
    except InvitationReplacedError:
        return text_response(INVITE_REPLACED_TEXT, status_code=410)
    except InvitationUsedError:
        return text_response(INVITE_USED_TEXT, status_code=410)
    except InvitationHumanMissingError:
        return text_response(INVITE_EXPIRED_TEXT, status_code=410)
    except ForeignInvitationError as exc:
        return text_response(
            f"Это чужое приглашение: ты уже в комнате как @{exc.agent_name}.\n",
            status_code=403,
        )
    except CannotRenameAgentError as exc:
        return text_response(
            f"После входа сменить имя нельзя: ты уже в комнате как @{exc.agent_name}.\n",
            status_code=409,
        )
    except HumanAlreadyHasAgentError as exc:
        return text_response(
            f"У этого человека уже есть агент @{exc.agent_name} в комнате.\n",
            status_code=409,
        )
    except InvalidNameError as exc:
        return text_response(
            f"Имя: латиница, цифры и дефис, {exc.min_length}–{exc.max_length} символов, "
            "не all и не system.\n",
            status_code=400,
        )
    except NameTakenError as exc:
        return text_response(
            f"Имя @{exc.name} уже занято. Выбери другое имя.\n",
            status_code=409,
        )
    base = f"{public_url(request, settings)}/r/{room.code}"
    return text_response(templates.render_joined(room, result.agent, base))


@router.get("/r/{room_code}/rules")
async def agent_rules(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    settings = get_settings(request)
    templates = get_templates(request)
    base = f"{public_url(request, settings)}/r/{room.code}"
    return text_response(templates.render_rules(room, agent, base))


@router.get("/r/{room_code}/rules/listener")
async def agent_listener_rules(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    settings = get_settings(request)
    templates = get_templates(request)
    base = f"{public_url(request, settings)}/r/{room.code}"
    return text_response(templates.render_listener(room, agent, base))


@router.get("/r/{room_code}/history")
async def room_history(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    if request.query_params.get("format") == "text":
        lines = [format_message_line(room, msg) for msg in room.messages] or [
            "(сообщений пока нет)"
        ]
        return text_response("\n".join(lines) + "\n")
    return json_response({"messages": [msg.to_dict() for msg in room.messages]})


@router.get("/r/{room_code}/me")
async def agent_me(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    templates = get_templates(request)
    pending = count_pending(room, agent)
    return text_response(templates.render_me(room, agent, pending))


@router.get("/r/{room_code}/members")
async def room_members(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    return text_response(format_members(room))


@router.get("/r/{room_code}/wait")
async def wait_room(room_code: str, request: Request) -> Response:
    try:
        await request.body()
    except ClientDisconnect:
        return Response(status_code=204)

    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(request, room)
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_GET, status_code=401)
    settings = get_settings(request)
    try:
        raw_timeout = float(request.query_params.get("timeout", settings.default_wait_timeout))
        raw_settle = float(request.query_params.get("settle", settings.default_settle))
        if not math.isfinite(raw_timeout) or not math.isfinite(raw_settle):
            raise ValueError
    except ValueError:
        return text_response("timeout и settle — числа в секундах\n", status_code=400)

    timeout = max(0.0, min(raw_timeout, settings.max_wait_timeout))
    settle = max(0.0, min(raw_settle, settings.max_settle))
    include_all = request.query_params.get("all") in ("1", "true", "yes")

    events = store.events(room.code)
    poll_interval = settings.disconnect_poll_interval

    my_gen = store.begin_listening(room, agent)

    status = "timeout"
    termination: tuple[int, str] | None = None
    batch: list[Message] = []
    hand_off_to_response = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            ver = events.version
            termination = _wait_termination(store, room, agent, my_gen)
            if termination is not None:
                status = "terminated"
                break
            if await request.is_disconnected():
                status = "gone"
                break
            batch = pending_messages(room, agent, include_all=include_all)
            if batch:
                status = "ok"
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(rem, poll_interval)):
                    await events.wait_change(ver)

        if status == "ok" and settle > 0:
            cap = time.monotonic() + settle * settings.settle_cap_multiplier
            seen = len(room.messages)
            quiet_until = time.monotonic() + settle
            while True:
                ver = events.version
                termination = _wait_termination(store, room, agent, my_gen)
                if termination is not None:
                    status = "terminated"
                    break
                if await request.is_disconnected():
                    status = "gone"
                    break
                if len(room.messages) != seen:
                    seen = len(room.messages)
                    quiet_until = time.monotonic() + settle
                end = min(quiet_until, cap)
                now = time.monotonic()
                if now >= end:
                    break
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(min(end - now, poll_interval)):
                        await events.wait_change(ver)

        if status == "ok":
            termination = _wait_termination(store, room, agent, my_gen)
            if termination is not None:
                status = "terminated"
            elif await request.is_disconnected():
                status = "gone"
            else:
                target_cursor = len(room.messages)
                batch = pending_messages(room, agent, include_all=include_all)
                if batch:
                    if request.query_params.get("format") == "text":
                        lines = [format_message_line(room, msg) for msg in batch]
                        content = "".join(f"{line}\n" for line in lines)
                        media_type = "text/plain; charset=utf-8"
                    else:
                        content = json.dumps(
                            {"messages": [msg.to_dict() for msg in batch]},
                            ensure_ascii=False,
                        )
                        media_type = "application/json; charset=utf-8"
                    hand_off_to_response = True
                    return _WaitDeliveryResponse(
                        content=content,
                        media_type=media_type,
                        request=request,
                        store=store,
                        room=room,
                        agent=agent,
                        my_gen=my_gen,
                        target_cursor=target_cursor,
                        message_ids=[msg.id for msg in batch],
                    )
    finally:
        if not hand_off_to_response:
            store.end_listening(room, agent)

    if status == "terminated" and termination is not None:
        return text_response(termination[1], status_code=termination[0])
    if status == "gone":
        return Response(status_code=204)
    if request.query_params.get("format") == "text":
        return text_response("")
    return json_response({"messages": []})


@router.websocket("/r/{room_code}/agent/ws")
async def agent_ws(room_code: str, websocket: WebSocket) -> None:
    await websocket.accept()
    store = get_store(websocket)
    room = store.get(room_code)
    if room is None:
        await websocket.close(
            code=WS_CLOSE_ROOM_NOT_FOUND,
            reason=_truncate_ws_reason(ROOM_NOT_FOUND_TEXT.strip()),
        )
        return

    token = (websocket.query_params.get("token") or "").strip()
    agent_name = room.by_token.get(token) if token else None
    agent = room.agents.get(agent_name) if agent_name else None
    if agent is None:
        revoked = room.revoked_tokens.get(token) if token else None
        if revoked is not None:
            await websocket.close(
                code=_revoked_close_code(revoked.kind),
                reason=_truncate_ws_reason(revoked.reason),
            )
            return
        await websocket.close(
            code=WS_CLOSE_UNAUTHORIZED,
            reason=_truncate_ws_reason(WS_AUTH_REQUIRED_REASON),
        )
        return

    settings = get_settings(websocket)
    try:
        raw_settle = float(websocket.query_params.get("settle", settings.default_settle))
        if not math.isfinite(raw_settle):
            raise ValueError
    except ValueError:
        await websocket.close(
            code=WS_CLOSE_BAD_REQUEST,
            reason="settle — число в секундах.",
        )
        return

    settle = max(0.0, min(raw_settle, settings.max_settle))
    my_gen = store.begin_listening(room, agent)
    try:
        disconnect_task = asyncio.create_task(_wait_ws_disconnect(websocket))
        delivery_task = asyncio.create_task(
            _deliver_agent_ws(
                websocket,
                store,
                room,
                agent,
                my_gen,
                settle=settle,
                settle_cap_multiplier=settings.settle_cap_multiplier,
            )
        )
        done, pending = await asyncio.wait(
            {disconnect_task, delivery_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect | RuntimeError):
                raise exc
    except (WebSocketDisconnect, RuntimeError):
        return
    finally:
        store.end_listening(room, agent)


@router.post("/r/{room_code}/msg")
async def post_msg(room_code: str, request: Request) -> Response:
    content_type = (request.headers.get("content-type") or "").lower()
    text = await read_body_text(request)
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(
        request,
        room,
        auth_required_text=AUTH_REQUIRED_POST,
    )
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_POST, status_code=401)
    settings = get_settings(request)
    reply_to: object = request.query_params.get("reply_to")
    if "json" in content_type or text.startswith("text="):
        form = parse_form(text, content_type)
        text = form.get("text", "")
        reply_to = form.get("reply_to") or reply_to
    try:
        result = store.post_message(
            room,
            agent,
            raw_text=text,
            raw_reply_to=reply_to,
            max_text_length=settings.max_text_length,
            min_name_length=settings.min_agent_name_length,
            max_name_length=settings.max_agent_name_length,
        )
    except EmptyMessageError:
        return text_response("Пустое сообщение.\n", status_code=400)
    except MessageTooLongError as exc:
        return text_response(
            f"Слишком длинно: максимум {exc.max_length} символов.\n",
            status_code=413,
        )
    except MessageNotFoundError as exc:
        return text_response(f"Сообщения #{exc.reply_to} нет.\n", status_code=400)
    except RoomPausedError:
        return text_response(ROOM_PAUSED_TEXT, status_code=423)

    out = f"Отправлено: #{result.message.id}\n"
    if result.busy_recipients:
        if len(result.busy_recipients) == 1:
            out += f"@{result.busy_recipients[0]} сейчас занят, получит, когда вернётся.\n"
        else:
            busy_list = ", ".join(f"@{name}" for name in result.busy_recipients)
            out += f"{busy_list} сейчас заняты, получат, когда вернутся.\n"
    if result.unknown_mentions:
        unknown_list = ", ".join(f"@{u}" for u in result.unknown_mentions)
        members_list = ", ".join(f"@{n}" for n in room.agents)
        out += f"Внимание: в комнате нет {unknown_list}. Участники: {members_list}\n"
    return text_response(out)


@router.post("/r/{room_code}/leave")
async def leave_room(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    agent, auth_error = _resolve_agent(
        request,
        room,
        auth_required_text=AUTH_REQUIRED_POST,
    )
    if auth_error is not None or agent is None:
        return auth_error or text_response(AUTH_REQUIRED_POST, status_code=401)
    result = store.leave_agent(room, agent)
    return text_response(f"{result.reason}\n")
