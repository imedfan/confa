import math
import time

from fastapi import APIRouter, Request, Response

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
from agent_room.domain.models import Human, Room
from agent_room.domain.operations import (
    AgentNotFoundError,
    EmptyHumanIdentityError,
    HumanAlreadyHasAgentError,
    InvalidNameError,
    InvalidPinError,
    NameTakenError,
    PinLockedError,
    suggest_agent_name,
)

router = APIRouter()

ROOM_NOT_FOUND_JSON = {"error": "Комнаты нет."}
SESSION_REQUIRED_JSON = {"error": "Нужен вход по PIN."}


def _render_room_page(room: Room | None, request: Request) -> Response:
    if room is None:
        return html_response(read_static_text("not_found.html"), status_code=404)
    if human_from_request(request, room) is not None:
        return html_response(read_static_text("view.html"))
    return html_response(read_static_text("entry.html"))


def _human_dict(human: Human, agent_name: str | None = None) -> dict[str, str | None]:
    return {
        "name": human.name,
        "role": human.role,
        "label": human.label,
        "agent": agent_name,
    }


@router.get("/")
async def home() -> Response:
    return html_response(read_static_text("home.html"))


@router.post("/rooms")
async def create_room(request: Request) -> Response:
    settings = get_settings(request)
    store = get_store(request)
    room = store.create()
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
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    settings = get_settings(request)
    content_type = request.headers.get("content-type") or ""
    form = parse_form(await read_body_text(request), content_type)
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

    resp = json_response(
        {
            "human": {
                "name": result.human.name,
                "role": result.human.role,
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
    store = get_store(request)
    room = store.get(room_code)
    if room is None:
        return json_response(ROOM_NOT_FOUND_JSON, status_code=404)
    human = human_from_request(request, room)
    if human is None:
        return json_response(SESSION_REQUIRED_JSON, status_code=401)
    settings = get_settings(request)
    templates = get_templates(request)
    content_type = request.headers.get("content-type") or ""
    form = parse_form(await read_body_text(request), content_type)
    try:
        invitation = store.create_invitation(
            room,
            human,
            raw_name=form.get("name") or "",
        )
    except HumanAlreadyHasAgentError as exc:
        return json_response(
            {"error": f"У вас уже есть агент @{exc.agent_name} в комнате."},
            status_code=409,
        )
    except InvalidNameError:
        return json_response(
            {"error": "Имя агента: латиница, цифры и дефис, 2–48 символов, не all и не system."},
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
    now = time.time()
    agent_by_human = {a.human_session_id: a.name for a in room.agents.values()}
    my_agent = agent_by_human.get(human.session_id)
    suggested_name = suggest_agent_name(room, exclude_session_id=human.session_id)
    return json_response(
        {
            "room": {
                "code": room.code,
                "link": base,
                "pin": room.pin,
                "paused": room.paused,
            },
            "me": _human_dict(human, my_agent),
            "can_invite": my_agent is None,
            "suggested_agent_name": suggested_name,
            "humans": [
                _human_dict(h, agent_by_human.get(h.session_id)) for h in room.humans.values()
            ],
            "agents": [
                {
                    "name": agent.name,
                    "human": agent.human_label,
                    "mine": agent.human_session_id == human.session_id,
                    "listening": agent.listening > 0,
                    "status": agent.status,
                    "seen_ago": int(now - agent.last_seen),
                }
                for agent in room.agents.values()
            ],
            "messages": [msg.to_dict() for msg in room.messages[since:]],
        }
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
