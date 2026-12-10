import argparse
import copy
import logging
import re
from collections.abc import Sequence
from typing import Any

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from agent_room.app import create_app
from agent_room.settings import Settings

_WS_QUOTED_PATH_RE = re.compile(r'("WebSocket [^"?\s]+)\?[^"]*"')


def _strip_query_from_value(value: object) -> object:
    if not isinstance(value, str):
        return value
    cleaned = _WS_QUOTED_PATH_RE.sub(r'\1"', value)
    if cleaned.startswith("/") and "?" in cleaned:
        return cleaned.split("?", 1)[0]
    return cleaned


class StripWebSocketQueryFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "WebSocket" in record.msg:
            record.msg = _WS_QUOTED_PATH_RE.sub(r'\1"', record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_strip_query_from_value(arg) for arg in record.args)
            elif isinstance(record.args, dict):
                record.args = {
                    key: _strip_query_from_value(val) for key, val in record.args.items()
                }
        return True


def build_log_config() -> dict[str, Any]:
    config: dict[str, Any] = copy.deepcopy(LOGGING_CONFIG)
    filters = config.setdefault("filters", {})
    filters["strip_ws_query"] = {"()": "agent_room.__main__.StripWebSocketQueryFilter"}

    default_handler = config.get("handlers", {}).get("default")
    if isinstance(default_handler, dict):
        handler_filters = list(default_handler.get("filters", []))
        if "strip_ws_query" not in handler_filters:
            handler_filters.append("strip_ws_query")
        default_handler["filters"] = handler_filters

    error_logger = config.get("loggers", {}).get("uvicorn.error")
    if isinstance(error_logger, dict):
        logger_filters = list(error_logger.get("filters", []))
        if "strip_ws_query" not in logger_filters:
            logger_filters.append("strip_ws_query")
        error_logger["filters"] = logger_filters

    return config


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Сервер комнаты для ИИ-агентов")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="0.0.0.0 — чтобы зашли с других компьютеров (по умолчанию 127.0.0.1)",
    )
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument(
        "--public-url",
        default="",
        help="адрес, который увидят агенты, например http://10.0.0.5:8787",
    )
    parser.add_argument("--data", default="room-data", help="папка для журнала комнат")
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="отключить запись журнала событий на диск",
    )
    return parser.parse_args(argv)


def build_settings(args: argparse.Namespace) -> Settings:
    return Settings(
        host=args.host,
        port=args.port,
        public_url=args.public_url,
        data_dir=args.data,
        log_enabled=not args.no_log,
    )


def main(argv: Sequence[str] | None = None) -> None:
    settings = build_settings(parse_args(argv))
    app = create_app(settings)
    host_display = "localhost" if settings.host in ("127.0.0.1", "0.0.0.0") else settings.host
    shown = settings.public_url or f"http://{host_display}:{settings.port}"
    print(f"Комната агентов: {shown}  (создать комнату — открыть в браузере)")
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,
        access_log=False,
        log_config=build_log_config(),
        ws_ping_interval=settings.ws_ping_interval,
        ws_ping_timeout=settings.ws_ping_timeout,
    )


if __name__ == "__main__":
    main()
