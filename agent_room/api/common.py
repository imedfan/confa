import json
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import Request, Response
from starlette.requests import HTTPConnection

from agent_room.domain.models import Agent, Human, Room
from agent_room.rendering import TemplateRenderer
from agent_room.settings import Settings
from agent_room.store import RoomStore

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ROOM_NOT_FOUND_TEXT = "Комнаты нет.\n"
SESSION_COOKIE_NAME = "room_session"


def get_settings(request: HTTPConnection) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_store(request: HTTPConnection) -> RoomStore:
    store: RoomStore = request.app.state.store
    return store


def get_templates(request: HTTPConnection) -> TemplateRenderer:
    templates: TemplateRenderer = request.app.state.templates
    return templates


def public_url(request: HTTPConnection, settings: Settings) -> str:
    if settings.public_url:
        return settings.public_url.rstrip("/")
    host = request.headers.get("host") or f"{settings.host}:{settings.port}"
    return f"http://{host}"


def text_response(
    body: str,
    status_code: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    headers = {"Cache-Control": "no-store"}
    if extra_headers:
        headers.update(extra_headers)
    return Response(
        content=body,
        status_code=status_code,
        media_type="text/plain; charset=utf-8",
        headers=headers,
    )


def read_static_text(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def html_response(body: str, status_code: int = 200) -> Response:
    return Response(
        content=body,
        status_code=status_code,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def json_response(
    obj: object,
    status_code: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    headers = {"Cache-Control": "no-store"}
    if extra_headers:
        headers.update(extra_headers)
    return Response(
        content=json.dumps(obj, ensure_ascii=False),
        status_code=status_code,
        media_type="application/json; charset=utf-8",
        headers=headers,
    )


async def read_body_text(request: Request) -> str:
    raw = await request.body()
    return raw.decode("utf-8", errors="replace").lstrip("\ufeff")


def _valid_utf8(value: str) -> str:
    return value.encode("utf-8", errors="replace").decode("utf-8")


def parse_form(text: str, content_type: str) -> dict[str, str]:
    if "json" in content_type.lower():
        try:
            data = json.loads(text or "{}")
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: "" if v is None else _valid_utf8(str(v)) for k, v in data.items()}
    return {k: v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}


def bearer_token(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def agent_from_request(request: Request, room: Room) -> Agent | None:
    token = bearer_token(request)
    name = room.by_token.get(token)
    return room.agents.get(name) if name else None


def revoked_reason_from_request(request: Request, room: Room) -> str | None:
    token = bearer_token(request)
    if not token:
        return None
    revoked = room.revoked_tokens.get(token)
    return revoked.reason if revoked is not None else None


def human_from_request(request: HTTPConnection, room: Room) -> Human | None:
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_id:
        return None
    return room.humans.get(session_id)
