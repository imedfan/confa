import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from agent_room.domain.models import Agent, Human, Invitation, Message, Room, new_agent
from agent_room.domain.operations import (
    AgentRemovedResult,
    EnterHumanResult,
    HumanLeftResult,
    JoinResult,
    PauseResult,
    PostMessageResult,
    create_invitation,
    disconnect_agent,
    enter_human,
    is_room_empty,
    join_by_invitation,
    leave_agent,
    leave_human,
    post_agent_message,
    set_paused,
    suggest_agent_name,
)

WS_CLOSE_BAD_REQUEST = 4400
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_ROOM_NOT_FOUND = 4404
WS_CLOSE_SUPERSEDED = 4409
WS_CLOSE_AGENT_LEFT = 4410
WS_CLOSE_AGENT_DISCONNECTED = 4411
WS_CLOSE_HUMAN_LEFT = 4412


def human_payload(human: Human, agent_name: str | None = None) -> dict[str, object]:
    return {
        "name": human.name,
        "role": human.role,
        "label": human.label,
        "agent": agent_name,
    }


def agent_payload(
    agent: Agent,
    human_session_id: str,
    *,
    include_seen_ago: bool = False,
    now: float | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "name": agent.name,
        "human": agent.human_label,
        "mine": agent.human_session_id == human_session_id,
        "listening": agent.listening > 0,
        "status": agent.status,
    }
    if include_seen_ago:
        ts_now = now if now is not None else time.time()
        data["seen_ago"] = int(ts_now - agent.last_seen)
    return data


def build_members_payload(
    room: Room,
    human: Human,
    *,
    include_seen_ago: bool = False,
) -> dict[str, object]:
    agent_by_human = {a.human_session_id: a.name for a in room.agents.values()}
    my_agent = agent_by_human.get(human.session_id)
    now = time.time() if include_seen_ago else None
    return {
        "me": human_payload(human, my_agent),
        "can_invite": my_agent is None,
        "suggested_agent_name": suggest_agent_name(room, exclude_session_id=human.session_id),
        "humans": [
            human_payload(h, agent_by_human.get(h.session_id)) for h in room.humans.values()
        ],
        "agents": [
            agent_payload(a, human.session_id, include_seen_ago=include_seen_ago, now=now)
            for a in room.agents.values()
        ],
    }


def build_room_snapshot(room: Room, human: Human, room_link: str) -> dict[str, object]:
    return {
        "type": "snapshot",
        "room": {
            "code": room.code,
            "link": room_link,
            "pin": room.pin,
            "paused": room.paused,
        },
        **build_members_payload(room, human),
        "messages": [msg.to_dict() for msg in room.messages],
    }


@dataclass(frozen=True)
class ClosePageSocket:
    code: int
    reason: str


PageEvent = dict[str, object] | ClosePageSocket


@dataclass(eq=False)
class PageSubscriber:
    human_session_id: str
    queue: asyncio.Queue[PageEvent]
    loop: asyncio.AbstractEventLoop


@dataclass(eq=False)
class LeaveTimer:
    loop: asyncio.AbstractEventLoop
    handle: asyncio.TimerHandle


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
        self._page_subscribers: dict[str, set[PageSubscriber]] = {}
        self._leave_timers: dict[tuple[str, str], LeaveTimer] = {}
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

    def _has_page_subscribers(self, room_code: str, human_session_id: str) -> bool:
        subscribers = self._page_subscribers.get(room_code)
        if not subscribers:
            return False
        return any(s.human_session_id == human_session_id for s in subscribers)

    def _cancel_timer(self, timer: LeaveTimer) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if current_loop is timer.loop:
            timer.handle.cancel()
        elif not timer.loop.is_closed():
            timer.loop.call_soon_threadsafe(timer.handle.cancel)

    def _cancel_leave_timer(self, room_code: str, human_session_id: str) -> None:
        timer = self._leave_timers.pop((room_code, human_session_id), None)
        if timer is not None:
            self._cancel_timer(timer)

    def _cancel_room_timers(self, room_code: str) -> None:
        keys = [key for key in self._leave_timers if key[0] == room_code]
        for key in keys:
            timer = self._leave_timers.pop(key, None)
            if timer is not None:
                self._cancel_timer(timer)

    def cancel_all_timers(self) -> None:
        timers = list(self._leave_timers.values())
        self._leave_timers.clear()
        for timer in timers:
            self._cancel_timer(timer)

    def _schedule_leave_timer(
        self,
        room_code: str,
        human_session_id: str,
        timeout: float,
    ) -> None:
        key = (room_code, human_session_id)
        self._cancel_leave_timer(room_code, human_session_id)
        loop = asyncio.get_running_loop()
        timer: LeaveTimer | None = None

        def _fire() -> None:
            if timer is not None and self._leave_timers.get(key) is timer:
                self._on_human_leave_timeout(room_code, human_session_id)

        handle = loop.call_later(max(0.0, timeout), _fire)
        timer = LeaveTimer(loop=loop, handle=handle)
        self._leave_timers[key] = timer

    def _on_human_leave_timeout(self, room_code: str, human_session_id: str) -> None:
        self._leave_timers.pop((room_code, human_session_id), None)
        if self._has_page_subscribers(room_code, human_session_id):
            return
        room = self.rooms.get(room_code)
        if room is None:
            return
        human = room.humans.get(human_session_id)
        if human is None:
            return
        self.leave_human(room, human)

    def subscribe_page(self, room_code: str, human_session_id: str) -> PageSubscriber:
        self._cancel_leave_timer(room_code, human_session_id)
        subscriber = PageSubscriber(
            human_session_id=human_session_id,
            queue=asyncio.Queue(),
            loop=asyncio.get_running_loop(),
        )
        self._page_subscribers.setdefault(room_code, set()).add(subscriber)
        return subscriber

    def unsubscribe_page(
        self,
        room_code: str,
        subscriber: PageSubscriber,
        *,
        leave_timeout: float | None = None,
    ) -> None:
        subscribers = self._page_subscribers.get(room_code)
        if subscribers is not None:
            subscribers.discard(subscriber)
            if not subscribers:
                self._page_subscribers.pop(room_code, None)
        if leave_timeout is None:
            return
        if self._has_page_subscribers(room_code, subscriber.human_session_id):
            return
        room = self.rooms.get(room_code)
        if room is None or subscriber.human_session_id not in room.humans:
            return
        self._schedule_leave_timer(room_code, subscriber.human_session_id, leave_timeout)

    def _push_page_event(self, subscriber: PageSubscriber, event: PageEvent) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if current_loop is subscriber.loop:
            subscriber.queue.put_nowait(event)
        elif not subscriber.loop.is_closed():
            subscriber.loop.call_soon_threadsafe(subscriber.queue.put_nowait, event)

    def _broadcast_page_event(self, room_code: str, event: dict[str, object]) -> None:
        room = self.rooms.get(room_code)
        subscribers = self._page_subscribers.get(room_code)
        if room is None or not subscribers:
            return
        for subscriber in list(subscribers):
            if subscriber.human_session_id in room.humans:
                self._push_page_event(subscriber, event)

    def _close_human_sockets(
        self,
        room_code: str,
        human_session_id: str,
        code: int,
        reason: str,
    ) -> None:
        subscribers = self._page_subscribers.get(room_code)
        if not subscribers:
            return
        close_event = ClosePageSocket(code=code, reason=reason)
        for subscriber in list(subscribers):
            if subscriber.human_session_id == human_session_id:
                self._push_page_event(subscriber, close_event)

    def _close_room(self, room: Room, ts: float) -> None:
        self.log(room, {"type": "room_close", "code": room.code, "ts": ts})
        self._cancel_room_timers(room.code)
        self.notify(room.code)
        self.rooms.pop(room.code, None)
        self._events.pop(room.code, None)
        subscribers = self._page_subscribers.get(room.code)
        if subscribers:
            close_event = ClosePageSocket(code=WS_CLOSE_ROOM_NOT_FOUND, reason="Комнаты нет.")
            for subscriber in list(subscribers):
                self._push_page_event(subscriber, close_event)

    def _broadcast_members(self, room: Room) -> None:
        subscribers = self._page_subscribers.get(room.code)
        if not subscribers:
            return
        for subscriber in list(subscribers):
            human = room.humans.get(subscriber.human_session_id)
            if human is None:
                continue
            event: dict[str, object] = {"type": "members", **build_members_payload(room, human)}
            self._push_page_event(subscriber, event)

    def _broadcast_message(self, room: Room, msg: Message) -> None:
        self._broadcast_page_event(room.code, {"type": "message", "message": msg.to_dict()})

    def _broadcast_pause(self, room: Room, paused: bool) -> None:
        self._broadcast_page_event(room.code, {"type": "pause", "paused": paused})

    def _broadcast_agent_status(self, room: Room, agent: Agent) -> None:
        self._broadcast_page_event(
            room.code,
            {
                "type": "agent_status",
                "agent": agent.name,
                "listening": agent.listening > 0,
                "status": agent.status,
            },
        )

    def begin_listening(self, room: Room, agent: Agent) -> int:
        was_listening = agent.listening > 0
        agent.gen += 1
        my_gen = agent.gen
        agent.listening += 1
        agent.last_seen = time.time()
        self.notify(room.code)
        if not was_listening and agent.name in room.agents:
            self._broadcast_agent_status(room, agent)
        return my_gen

    def end_listening(self, room: Room, agent: Agent) -> None:
        was_listening = agent.listening > 0
        agent.listening = max(0, agent.listening - 1)
        agent.last_seen = time.time()
        if was_listening and agent.listening == 0 and agent.name in room.agents:
            self._broadcast_agent_status(room, agent)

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
        self._broadcast_members(room)
        self._broadcast_message(room, result.system_message)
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
            self._broadcast_members(room)
            if result.system_message is not None:
                self._broadcast_message(room, result.system_message)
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
        self._broadcast_message(room, result.message)
        return result

    def set_paused(self, room: Room, paused: bool) -> PauseResult:
        result = set_paused(room, paused)
        if result.changed and result.system_message is not None:
            event_type = "pause" if paused else "resume"
            self.log(room, {"type": event_type, "ts": result.system_message.ts})
            self._log_message(room, result.system_message)
            self.notify(room.code)
            self._broadcast_pause(room, result.paused)
            self._broadcast_message(room, result.system_message)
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
        if is_room_empty(room):
            self._close_room(room, result.system_message.ts)
        else:
            self.notify(room.code)
            self._broadcast_members(room)
            self._broadcast_message(room, result.system_message)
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
        if is_room_empty(room):
            self._close_room(room, result.system_message.ts)
        else:
            self.notify(room.code)
            self._broadcast_members(room)
            self._broadcast_message(room, result.system_message)
        return result

    def leave_human(self, room: Room, human: Human) -> HumanLeftResult:
        self._cancel_leave_timer(room.code, human.session_id)
        result = leave_human(room, human)
        self.log(
            room,
            {
                "type": "human_leave",
                "label": result.human_label,
                "agent": result.agent_name,
                "ts": result.system_message.ts,
            },
        )
        self._log_message(room, result.system_message)
        if result.room_empty:
            self._close_room(room, result.system_message.ts)
        else:
            self._close_human_sockets(
                room.code,
                human.session_id,
                WS_CLOSE_UNAUTHORIZED,
                "Вы вышли из комнаты.",
            )
            self.notify(room.code)
            self._broadcast_members(room)
            self._broadcast_message(room, result.system_message)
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
                elif event_type == "human_leave":
                    agent_name = ev.get("agent")
                    if isinstance(agent_name, str) and agent_name:
                        removed = room.agents.pop(agent_name, None)
                        if removed is not None:
                            room.by_token.pop(removed.token, None)
                        room.used_agent_names.add(agent_name)
                elif event_type == "room_close":
                    return None
                elif event_type == "pause":
                    room.paused = True
                elif event_type == "resume":
                    room.paused = False
        return room
