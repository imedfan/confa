import math
import time

from fastapi import APIRouter, Request, Response

from agent_room.api.common import (
    ROOM_NOT_FOUND_TEXT,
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
    text_response,
)
from agent_room.domain.models import Human, Room
from agent_room.domain.operations import (
    EmptyHumanIdentityError,
    InvalidPinError,
    PinLockedError,
)

router = APIRouter()

ROOM_NOT_FOUND_JSON = {"error": "Комнаты нет."}
SESSION_REQUIRED_JSON = {"error": "Нужен вход по PIN."}


def _wants_html(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "text/html" in accept


def _render_room_page(room: Room | None, request: Request) -> Response:
    if room is None:
        return html_response(read_static_text("not_found.html"), status_code=404)
    if human_from_request(request, room) is not None:
        return html_response(read_static_text("view.html"))
    return html_response(read_static_text("entry.html"))


def _human_dict(human: Human) -> dict[str, str]:
    return {"name": human.name, "role": human.role, "label": human.label}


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
async def room_entry_or_instructions(room_code: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_code)
    if _wants_html(request):
        return _render_room_page(room, request)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    settings = get_settings(request)
    templates = get_templates(request)
    base = f"{public_url(request, settings)}/r/{room.code}"
    return text_response(templates.render_instructions(room, base))


@router.get("/r/{room_code}/view")
async def view_room(room_code: str, request: Request) -> Response:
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

    resp = json_response({"human": _human_dict(result.human)})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=result.human.session_id,
        path=f"/r/{room.code}",
        httponly=True,
        samesite="lax",
    )
    return resp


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
    return json_response(
        {
            "room": {
                "code": room.code,
                "link": base,
                "pin": room.pin,
                "paused": room.paused,
            },
            "me": _human_dict(human),
            "humans": [_human_dict(h) for h in room.humans.values()],
            "agents": [
                {
                    "name": agent.name,
                    "about": agent.about,
                    "listening": agent.listening > 0,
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
