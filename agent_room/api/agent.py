import asyncio
import contextlib
import math
import time

from fastapi import APIRouter, Request, Response
from starlette.requests import ClientDisconnect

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
from agent_room.domain.models import Agent, Message, Room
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

router = APIRouter()

AUTH_REQUIRED_GET = (
    "Нужен заголовок Authorization: Bearer <токен>. Токен выдаётся при входе по приглашению.\n"
)
AUTH_REQUIRED_POST = "Нужен заголовок Authorization: Bearer <токен>.\n"
INVALID_NAME_TEXT = "Имя: латиница, цифры и дефис, 2–48 символов, не all и не system.\n"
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
    return text_response(templates.render_invitation(room, human, invitation, invite_link))


@router.post("/r/{room_code}/invite/{invite_code}")
async def accept_invitation(room_code: str, invite_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    settings = get_settings(request)
    templates = get_templates(request)
    content_type = request.headers.get("content-type") or ""
    form = parse_form(await read_body_text(request), content_type)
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
    except InvalidNameError:
        return text_response(INVALID_NAME_TEXT, status_code=400)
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

    try:
        await request.body()
    except ClientDisconnect:
        return Response(status_code=204)

    revoked_reason = room.revoked_tokens.get(agent.token)
    if revoked_reason is not None:
        return text_response(f"{revoked_reason}\n", status_code=410)

    events = store.events(room.code)
    poll_interval = settings.disconnect_poll_interval

    agent.gen += 1
    my_gen = agent.gen
    agent.listening += 1
    agent.last_seen = time.time()
    events.notify()

    status = "timeout"
    batch: list[Message] = []
    try:
        deadline = time.monotonic() + timeout
        while True:
            ver = events.version
            revoked_reason = room.revoked_tokens.get(agent.token)
            if revoked_reason is not None:
                status = "revoked"
                break
            if agent.gen != my_gen:
                status = "superseded"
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
                revoked_reason = room.revoked_tokens.get(agent.token)
                if revoked_reason is not None:
                    status = "revoked"
                    break
                if agent.gen != my_gen:
                    status = "superseded"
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
            revoked_reason = room.revoked_tokens.get(agent.token)
            if revoked_reason is not None:
                status = "revoked"
            elif await request.is_disconnected():
                status = "gone"
            else:
                batch = pending_messages(room, agent, include_all=include_all)
                agent.cursor = len(room.messages)
    finally:
        agent.listening -= 1
        agent.last_seen = time.time()

    if status == "revoked" and revoked_reason is not None:
        return text_response(f"{revoked_reason}\n", status_code=410)
    if status == "superseded":
        return text_response(SUPERSEDED_TEXT, status_code=409)
    if status == "gone":
        return Response(status_code=204)
    if request.query_params.get("format") == "text":
        lines = [format_message_line(room, msg) for msg in batch]
        return text_response("".join(f"{line}\n" for line in lines))
    return json_response({"messages": [msg.to_dict() for msg in batch]})


@router.post("/r/{room_code}/msg")
async def post_msg(room_code: str, request: Request) -> Response:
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
    content_type = (request.headers.get("content-type") or "").lower()
    text = await read_body_text(request)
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
