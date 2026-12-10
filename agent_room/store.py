import asyncio
import json
import secrets
import time
from pathlib import Path

from agent_room.domain.models import Agent, Message, Room, new_agent
from agent_room.domain.operations import (
    JoinResult,
    PauseResult,
    PostMessageResult,
    join_agent,
    post_agent_message,
    set_paused,
)


class RoomEvents:
    def __init__(self) -> None:
        self._version: int = 0
        self._waiters: set[asyncio.Event] = set()

    @property
    def version(self) -> int:
        return self._version

    def notify(self) -> None:
        self._version += 1
        waiters = list(self._waiters)
        self._waiters.clear()
        for waiter in waiters:
            waiter.set()

    async def wait_change(self, seen_version: int) -> None:
        if self._version != seen_version:
            return
        waiter = asyncio.Event()
        self._waiters.add(waiter)
        try:
            await waiter.wait()
        finally:
            self._waiters.discard(waiter)


class RoomStore:
    def __init__(self, data_dir: str) -> None:
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.rooms: dict[str, Room] = {}
        self._events: dict[str, RoomEvents] = {}
        self._load()

    def path(self, room_id: str) -> Path:
        return self.dir / f"{room_id}.jsonl"

    def log(self, room: Room, event: dict[str, object]) -> None:
        with self.path(room.id).open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _log_message(self, room: Room, msg: Message) -> None:
        self.log(room, {"type": "msg", **msg.to_dict()})
        print(f"[{room.id}] #{msg.id} {msg.author}: {msg.text[:100]!r}")

    def create(self, title: str, goal: str, budget: int) -> Room:
        room_id = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
        room = Room(
            id=room_id,
            title=title,
            goal=goal,
            budget=budget,
            created=time.time(),
        )
        self.rooms[room_id] = room
        self._events[room_id] = RoomEvents()
        self.log(
            room,
            {
                "type": "room",
                "id": room_id,
                "title": title,
                "goal": goal,
                "budget": budget,
                "created": room.created,
            },
        )
        return room

    def get(self, room_id: str) -> Room | None:
        return self.rooms.get(room_id)

    def events(self, room_id: str) -> RoomEvents:
        room_events = self._events.get(room_id)
        if room_events is None:
            room_events = RoomEvents()
            self._events[room_id] = room_events
        return room_events

    def notify(self, room_id: str) -> None:
        room_events = self._events.get(room_id)
        if room_events is not None:
            room_events.notify()

    def join(
        self,
        room: Room,
        raw_name: str,
        raw_about: str,
        max_about_length: int,
        current_agent: Agent | None = None,
    ) -> JoinResult:
        result = join_agent(
            room,
            raw_name,
            raw_about,
            max_about_length=max_about_length,
            current_agent=current_agent,
        )
        if result.is_new:
            agent = result.agent
            self.log(
                room,
                {
                    "type": "join",
                    "name": agent.name,
                    "token": agent.token,
                    "about": agent.about,
                    "ts": agent.joined,
                },
            )
            if result.system_message is not None:
                self._log_message(room, result.system_message)
            self.notify(room.id)
        return result

    def post_message(
        self,
        room: Room,
        agent: Agent,
        raw_text: str,
        raw_reply_to: object,
        max_text_length: int,
    ) -> PostMessageResult:
        result = post_agent_message(
            room,
            agent,
            raw_text,
            raw_reply_to,
            max_text_length=max_text_length,
        )
        self._log_message(room, result.message)
        if result.auto_paused and result.auto_pause_message is not None:
            self.log(room, {"type": "pause", "ts": result.auto_pause_message.ts, "auto": True})
            self._log_message(room, result.auto_pause_message)
        self.notify(room.id)
        return result

    def set_paused(self, room: Room, paused: bool) -> PauseResult:
        result = set_paused(room, paused)
        if result.changed and result.system_message is not None:
            event_type = "pause" if paused else "resume"
            self.log(room, {"type": event_type, "ts": result.system_message.ts})
            self._log_message(room, result.system_message)
            self.notify(room.id)
        return result

    def _load(self) -> None:
        for file_path in sorted(self.dir.iterdir()):
            if file_path.suffix != ".jsonl" or not file_path.is_file():
                continue
            room = self._replay_file(file_path)
            if room is not None:
                for agent in room.agents.values():
                    agent.cursor = len(room.messages)
                self.rooms[room.id] = room
                self._events[room.id] = RoomEvents()
        if self.rooms:
            print(f"Загружено комнат: {len(self.rooms)}")

    def _replay_file(self, file_path: Path) -> Room | None:
        room: Room | None = None
        with file_path.open(encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                event_type = ev.get("type")
                if event_type == "room":
                    room = Room(
                        id=str(ev["id"]),
                        title=str(ev["title"]),
                        goal=str(ev.get("goal", "")),
                        budget=int(ev.get("budget", 40)),
                        created=float(ev.get("created", time.time())),
                    )
                elif room is None:
                    continue
                elif event_type == "join":
                    name = str(ev["name"])
                    token = str(ev["token"])
                    about = str(ev.get("about", ""))
                    ts_val = ev.get("ts")
                    ts = float(ts_val) if isinstance(ts_val, int | float) else None
                    room.agents[name] = new_agent(name, token, about, ts)
                    room.by_token[token] = name
                elif event_type == "msg":
                    msg_data = {k: v for k, v in ev.items() if k != "type"}
                    msg = Message.from_dict(msg_data)
                    room.messages.append(msg)
                    if msg.kind == "agent":
                        room.agent_count += 1
                elif event_type == "pause":
                    room.paused = True
                elif event_type == "resume":
                    room.paused = False
                    room.agent_count = 0
        return room
