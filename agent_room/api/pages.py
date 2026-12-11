import asyncio
import contextlib
import math
import time

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect

from agent_room.api.common import (
    SESSION_COOKIE_NAME,
    get_settings,
    get_store,
    get_templates,
    html_response,
    human_from_request,
    json_response,
    parse_form,
    public_url,
    read_body_text,
    read_static_text,
)
from agent_room.domain.delivery import format_history_markdown
from agent_room.domain.models import Room
from agent_room.domain.operations import (
    AgentNotFoundError,
    EmptyHumanIdentityError,
    HumanAlreadyHasAgentError,
    InvalidAgentClientError,
    InvalidNameError,
    InvalidPinError,
    NameTakenError,
    PinLockedError,
)
from agent_room.store import (
    WS_CLOSE_ROOM_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
    ClosePageSocket,
    PageEvent,
    build_members_payload,
    build_room_snapshot,
)

router = APIRouter()

ROOM_NOT_FOUND_JSON = {"error": "Комнаты нет."}
SESSION_REQUIRED_JSON = {"error": "Нужен вход по PIN."}
AGENT_CLIENT_REQUIRED_JSON = {"error": "Выберите агента: claude, cursor или codex."}


def _render_room_page(room: Room | None, request: Request) -> Response:
    if room is None:
        return html_response(read_static_text("not_found.html"), status_code=404)
    if human_from_request(request, room) is not None:
        return html_response(read_static_text("view.html"))
    return html_response(read_static_text("entry.html"))


async def _wait_page_disconnect(websocket: WebSocket) -> None:
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
    except WebSocketDisconnect:
        return


async def _send_page_events(
    websocket: WebSocket,
    queue: asyncio.Queue[PageEvent],
) -> None:
    try:
        while True:
            event = await queue.get()
            if isinstance(event, ClosePageSocket):
                await websocket.close(code=event.code, reason=event.reason)
                return
            await websocket.send_json(event)
    except WebSocketDisconnect:
        return


@router.get("/")
async def home() -> Response:
    return html_response(read_static_text("home.html"))


@router.post("/rooms")
async def create_room(request: Request) -> Response:
    settings = get_settings(request)
    store = get_store(request)
    room = store.create(empty_timeout=settings.empty_room_timeout)
    print(f"[{room.code}] создана комната")
    link = f"{public_url(request, settings)}/r/{room.code}"
    return json_response(
        {"code": room.code, "link": link, "pin": room.pin},
        status_code=201,
    )


@router.get("/r/{room_code}")
async def room_page(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    return _render_room_page(room, request)


@router.post("/r/{room_code}/enter")
async def enter_room(room_code: str, request: Request) -> Response:
    content_type = request.headers.get("content-type") or ""
    body_text = await read_body_text(request)
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    settings = get_settings(request)
    form = parse_form(body_text, content_type)
    try:
        result = store.enter_human(
            room,
            raw_pin=form.get("pin") or "",
            raw_name=form.get("name") or "",
            raw_role=form.get("role") or "",
            max_name_length=settings.max_human_name_length,
            max_role_length=settings.max_human_role_length,
            pin_max_attempts=settings.pin_max_attempts,
            pin_lockout_seconds=settings.pin_lockout_seconds,
            leave_timeout=settings.human_leave_timeout,
            raw_agent_client=form.get("agent") or "",
        )
    except PinLockedError as exc:
        retry_after = max(1, math.ceil(exc.retry_after))
        return json_response(
            {"error": "Слишком много неверных PIN. Попробуйте позже."},
            status_code=429,
            extra_headers={"Retry-After": str(retry_after)},
        )
    except InvalidPinError:
        return json_response({"error": "Неверный PIN."}, status_code=403)
    except EmptyHumanIdentityError:
        return json_response({"error": "Укажите имя или роль."}, status_code=400)
    except InvalidAgentClientError:
        return json_response(AGENT_CLIENT_REQUIRED_JSON, status_code=400)

    resp = json_response(
        {
            "human": {
                "name": result.human.name,
                "role": result.human.role,
                "agent_client": result.human.agent_client,
                "label": result.human.label,
            }
        }
    )
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=result.human.session_id,
        path=f"/r/{room.code}",
        httponly=True,
        samesite="lax",
    )
    return resp


@router.post("/r/{room_code}/invite")
async def invite_agent(room_code: str, request: Request) -> Response:
    content_type = request.headers.get("content-type") or ""
    body_text = await read_body_text(request)
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    human = human_from_request(request, room)
    if human is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    settings = get_settings(request)
    templates = get_templates(request)
    form = parse_form(body_text, content_type)
    try:
        invitation = store.create_invitation(
            room,
            human,
            raw_name=form.get("name") or "",
            min_name_length=settings.min_agent_name_length,
            max_name_length=settings.max_agent_name_length,
            raw_agent_client=form.get("agent") or "",
        )
    except InvalidAgentClientError:
        return json_response(AGENT_CLIENT_REQUIRED_JSON, status_code=400)
    except HumanAlreadyHasAgentError as exc:
        return json_response(
            {"error": f"У вас уже есть агент @{exc.agent_name} в комнате."},
            status_code=409,
        )
    except InvalidNameError as exc:
        return json_response(
            {
                "error": (
                    f"Имя агента: латиница, цифры и дефис, "
                    f"{exc.min_length}–{exc.max_length} символов, не all и не system."
                )
            },
            status_code=400,
        )
    except NameTakenError as exc:
        return json_response(
            {"error": f"Имя @{exc.name} уже занято."},
            status_code=409,
        )

    invite_link = f"{public_url(request, settings)}/r/{room.code}/invite/{invitation.code}"
    prompt = templates.render_prompt(invite_link)
    return json_response(
        {
            "name": invitation.suggested_name,
            "link": invite_link,
            "prompt": prompt,
        },
        status_code=201,
    )


@router.get("/r/{room_code}/feed")
async def room_feed(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    human = human_from_request(request, room)
    if human is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    settings = get_settings(request)
    base = f"{public_url(request, settings)}/r/{room.code}"
    try:
        since = max(0, int(request.query_params.get("since", "0")))
    except ValueError:
        since = 0
    return json_response(
        {
            "room": {
                "code": room.code,
                "link": base,
                "pin": room.pin,
                "paused": room.paused,
            },
            **build_members_payload(
                room,
                human,
                include_seen_ago=True,
                min_name_length=settings.min_agent_name_length,
                max_name_length=settings.max_agent_name_length,
            ),
            "messages": [msg.to_dict() for msg in room.messages[since:]],
        }
    )


@router.get("/r/{room_code}/export")
async def export_history(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    if human_from_request(request, room) is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    now = time.time()
    filename = f"room-{room.code}-{time.strftime('%Y-%m-%d', time.localtime(now))}.md"
    return Response(
        content=format_history_markdown(room, now),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.websocket("/r/{room_code}/ws")
async def room_page_ws(room_code: str, websocket: WebSocket) -> None:
    await websocket.accept()
    store = get_store(websocket)
    room = store.get(room_code)
    if room is None:
        await websocket.close(code=WS_CLOSE_ROOM_NOT_FOUND, reason=ROOM_NOT_FOUND_JSON["error"])
        return
    human = human_from_request(websocket, room)
    if human is None:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason=SESSION_REQUIRED_JSON["error"])
        return

    settings = get_settings(websocket)
    room_link = f"{public_url(websocket, settings)}/r/{room.code}"
    snapshot = build_room_snapshot(
        room,
        human,
        room_link,
        min_name_length=settings.min_agent_name_length,
        max_name_length=settings.max_agent_name_length,
    )
    subscriber = store.subscribe_page(room.code, human.session_id)
    try:
        await websocket.send_json(snapshot)
        disconnect_task = asyncio.create_task(_wait_page_disconnect(websocket))
        send_task = asyncio.create_task(_send_page_events(websocket, subscriber.queue))
        done, pending = await asyncio.wait(
            {disconnect_task, send_task},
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
        store.unsubscribe_page(
            room.code,
            subscriber,
            leave_timeout=settings.human_leave_timeout,
        )


@router.post("/r/{room_code}/pause")
async def pause_room(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    if human_from_request(request, room) is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    result = store.set_paused(room, True)
    return json_response({"paused": result.paused})


@router.post("/r/{room_code}/resume")
async def resume_room(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    if human_from_request(request, room) is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    result = store.set_paused(room, False)
    return json_response({"paused": result.paused})


@router.post("/r/{room_code}/agents/{agent_name}/disconnect")
async def disconnect_room_agent(
    room_code: str,
    agent_name: str,
    request: Request,
) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    human = human_from_request(request, room)
    if human is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    try:
        result = store.disconnect_agent(room, human, agent_name)
    except AgentNotFoundError as exc:
        return json_response(
            {"error": f"Агент @{exc.name} не найден в комнате."},
            status_code=404,
        )
    return json_response({"disconnected": result.agent_name, "by": human.label})


@router.post("/r/{room_code}/exit")
async def exit_room(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    human = human_from_request(request, room)
    if human is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    result = store.leave_human(room, human)
    resp = json_response(
        {
            "left": result.human_label,
            "agent": result.agent_name,
            "room_closed": result.room_empty,
        }
    )
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path=f"/r/{room.code}")
    return resp
