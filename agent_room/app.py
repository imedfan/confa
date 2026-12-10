from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import MappingProxyType

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from agent_room.api import agent_router, pages_router
from agent_room.api.common import STATIC_DIR, text_response
from agent_room.rendering import TemplateRenderer
from agent_room.settings import Settings
from agent_room.store import RoomStore

_HTTP_ERROR_TEXTS = MappingProxyType(
    {
        400: "Некорректный запрос.",
        401: "Нужна авторизация.",
        403: "Доступ запрещён.",
        404: "Маршрут не найден.",
        405: "Метод не поддерживается.",
    }
)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    app.state.store.cancel_all_timers()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings()
    app = FastAPI(lifespan=_lifespan)
    app.state.settings = resolved
    app.state.store = RoomStore(
        resolved.data_dir,
        log_enabled=resolved.log_enabled,
        min_agent_name_length=resolved.min_agent_name_length,
        max_agent_name_length=resolved.max_agent_name_length,
    )
    app.state.templates = TemplateRenderer()
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(pages_router)
    app.include_router(agent_router)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> Response:
        extra_headers = dict(exc.headers) if exc.headers else None
        message = _HTTP_ERROR_TEXTS.get(exc.status_code) or f"Ошибка HTTP {exc.status_code}."
        return text_response(
            f"{message}\n",
            status_code=exc.status_code,
            extra_headers=extra_headers,
        )

    return app
