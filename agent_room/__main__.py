import argparse
from collections.abc import Sequence

import uvicorn

from agent_room.app import create_app
from agent_room.settings import Settings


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
        ws_ping_interval=settings.ws_ping_interval,
        ws_ping_timeout=settings.ws_ping_timeout,
    )


if __name__ == "__main__":
    main()
