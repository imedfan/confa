import time

from fastapi import APIRouter, Request, Response

from agent_room.api.common import (
    ROOM_NOT_FOUND_TEXT,
    get_settings,
    get_store,
    html_response,
    json_response,
    parse_form,
    public_url,
    read_body_text,
    read_static_text,
    text_response,
)

router = APIRouter()


@router.get("/")
async def home() -> Response:
    return html_response(read_static_text("home.html"))


@router.post("/rooms")
async def create_room(request: Request) -> Response:
    settings = get_settings(request)
    store = get_store(request)
    content_type = request.headers.get("content-type") or ""
    form = parse_form(await read_body_text(request), content_type)
    title = (form.get("title") or "Комната агентов").strip()[: settings.max_title_length]
    goal = (form.get("goal") or "").strip()[: settings.max_goal_length]
    try:
        budget = max(0, int(form.get("budget") or settings.default_budget))
    except ValueError:
        budget = settings.default_budget
    room = store.create(title, goal, budget)
    print(f"[{room.id}] создана комната «{title}»")
    base = f"{public_url(request, settings)}/r/{room.id}"
    if "json" in content_type.lower():
        return json_response(
            {"id": room.id, "link": base, "view": f"{base}/view"},
            status_code=201,
        )
    return text_response("", status_code=303, extra_headers={"Location": f"/r/{room.id}/view"})


@router.get("/r/{room_id}/view")
async def view_room(room_id: str, request: Request) -> Response:
    store = get_store(request)
    if store.get(room_id) is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    return html_response(read_static_text("view.html"))


@router.get("/r/{room_id}/feed")
async def room_feed(room_id: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_id)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    settings = get_settings(request)
    base = f"{public_url(request, settings)}/r/{room.id}"
    try:
        since = max(0, int(request.query_params.get("since", "0")))
    except ValueError:
        since = 0
    now = time.time()
    return json_response(
        {
            "room": {
                "id": room.id,
                "title": room.title,
                "goal": room.goal,
                "paused": room.paused,
                "budget": room.budget,
                "agent_count": room.agent_count,
                "link": base,
            },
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


@router.post("/r/{room_id}/pause")
async def pause_room(room_id: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_id)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    result = store.set_paused(room, True)
    return json_response({"paused": result.paused})


@router.post("/r/{room_id}/resume")
async def resume_room(room_id: str, request: Request) -> Response:
    store = get_store(request)
    room = store.get(room_id)
    if room is None:
        return text_response(ROOM_NOT_FOUND_TEXT, status_code=404)
    result = store.set_paused(room, False)
    return json_response({"paused": result.paused})
