import asyncio
import json
import secrets
import time
from pathlib import Path

from agent_room.domain.models import Agent, Human, Invitation, Message, Room, new_agent
from agent_room.domain.operations import (
    AgentRemovedResult,
    EnterHumanResult,
    JoinResult,
    PauseResult,
    PostMessageResult,
    create_invitation,
    disconnect_agent,
    enter_human,
    join_by_invitation,
    leave_agent,
    post_agent_message,
    set_paused,
)


def _generate_pin() -> str:
    return f"{secrets.randbelow(10000):04d}"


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

    def path(self, room_code: str) -> Path:
        return self.dir / f"{room_code}.jsonl"

    def log(self, room: Room, event: dict[str, object]) -> None:
        with self.path(room.code).open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _log_message(self, room: Room, msg: Message) -> None:
        self.log(room, {"type": "msg", **msg.to_dict()})
        print(f"[{room.code}] #{msg.id} {msg.author}: {msg.text[:100]!r}")

    def create(self) -> Room:
        room_code = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
        room = Room(
            code=room_code,
            pin=_generate_pin(),
            created=time.time(),
        )
        self.rooms[room_code] = room
        self._events[room_code] = RoomEvents()
        self.log(
            room,
            {
                "type": "room",
                "code": room_code,
                "created": room.created,
            },
        )
        return room

    def get(self, room_code: str) -> Room | None:
        return self.rooms.get(room_code)

    def events(self, room_code: str) -> RoomEvents:
        room_events = self._events.get(room_code)
        if room_events is None:
            room_events = RoomEvents()
            self._events[room_code] = room_events
        return room_events

    def notify(self, room_code: str) -> None:
        room_events = self._events.get(room_code)
        if room_events is not None:
            room_events.notify()

    def enter_human(
        self,
        room: Room,
        raw_pin: str,
        raw_name: str,
        raw_role: str,
        max_name_length: int,
        max_role_length: int,
        pin_max_attempts: int,
        pin_lockout_seconds: float,
    ) -> EnterHumanResult:
        result = enter_human(
            room,
            raw_pin=raw_pin,
            raw_name=raw_name,
            raw_role=raw_role,
            max_name_length=max_name_length,
            max_role_length=max_role_length,
            pin_max_attempts=pin_max_attempts,
            pin_lockout_seconds=pin_lockout_seconds,
        )
        self.log(
            room,
            {
                "type": "human_enter",
                "label": result.human.label,
                "ts": result.human.joined,
            },
        )
        self._log_message(room, result.system_message)
        self.notify(room.code)
        return result

    def create_invitation(
        self,
        room: Room,
        human: Human,
        raw_name: str = "",
    ) -> Invitation:
        invitation = create_invitation(room, human, raw_name=raw_name)
        self.log(
            room,
            {
                "type": "invite",
                "human": human.label,
                "suggested_name": invitation.suggested_name,
                "ts": invitation.created,
            },
        )
        return invitation

    def join_by_invitation(
        self,
        room: Room,
        invite_code: str,
        raw_name: str = "",
        current_agent: Agent | None = None,
    ) -> JoinResult:
        result = join_by_invitation(
            room,
            invite_code,
            raw_name=raw_name,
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
                    "human": agent.human_label,
                    "ts": agent.joined,
                },
            )
            if result.system_message is not None:
                self._log_message(room, result.system_message)
            self.notify(room.code)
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
        self.notify(room.code)
        return result

    def set_paused(self, room: Room, paused: bool) -> PauseResult:
        result = set_paused(room, paused)
        if result.changed and result.system_message is not None:
            event_type = "pause" if paused else "resume"
            self.log(room, {"type": event_type, "ts": result.system_message.ts})
            self._log_message(room, result.system_message)
            self.notify(room.code)
        return result

    def leave_agent(self, room: Room, agent: Agent) -> AgentRemovedResult:
        result = leave_agent(room, agent)
        self.log(
            room,
            {
                "type": "leave",
                "name": result.agent_name,
                "ts": result.system_message.ts,
            },
        )
        self._log_message(room, result.system_message)
        self.notify(room.code)
        return result

    def disconnect_agent(
        self,
        room: Room,
        human: Human,
        raw_agent_name: str,
    ) -> AgentRemovedResult:
        result = disconnect_agent(room, human, raw_agent_name)
        self.log(
            room,
            {
                "type": "disconnect",
                "name": result.agent_name,
                "by": human.label,
                "ts": result.system_message.ts,
            },
        )
        self._log_message(room, result.system_message)
        self.notify(room.code)
        return result

    def _load(self) -> None:
        for file_path in sorted(self.dir.iterdir()):
            if file_path.suffix != ".jsonl" or not file_path.is_file():
                continue
            room = self._replay_file(file_path)
            if room is not None:
                for agent in room.agents.values():
                    agent.cursor = len(room.messages)
                self.rooms[room.code] = room
                self._events[room.code] = RoomEvents()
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
                    code = str(ev.get("code") or ev["id"])
                    room = Room(
                        code=code,
                        pin=_generate_pin(),
                        created=float(ev.get("created", time.time())),
                    )
                elif room is None:
                    continue
                elif event_type == "join":
                    name = str(ev["name"])
                    token = str(ev["token"])
                    human_label = str(ev.get("human") or ev.get("about") or "")
                    ts_val = ev.get("ts")
                    ts = float(ts_val) if isinstance(ts_val, int | float) else None
                    room.agents[name] = new_agent(name, token, "", human_label, ts)
                    room.by_token[token] = name
                    room.used_agent_names.add(name)
                elif event_type == "msg":
                    msg_data = {k: v for k, v in ev.items() if k != "type"}
                    msg = Message.from_dict(msg_data)
                    room.messages.append(msg)
                elif event_type in ("leave", "disconnect"):
                    name = str(ev["name"])
                    removed = room.agents.pop(name, None)
                    if removed is not None:
                        room.by_token.pop(removed.token, None)
                    room.used_agent_names.add(name)
                elif event_type == "pause":
                    room.paused = True
                elif event_type == "resume":
                    room.paused = False
        return room
