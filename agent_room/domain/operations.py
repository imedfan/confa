import secrets
import time
from dataclasses import dataclass

from agent_room.domain.delivery import extract_mentions, unknown_mentions
from agent_room.domain.models import (
    NAME_RE,
    RESERVED_NAMES,
    Agent,
    Human,
    Message,
    Room,
    new_agent,
)


class DomainError(Exception):
    pass


class InvalidNameError(DomainError):
    pass


class NameTakenError(DomainError):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class EmptyMessageError(DomainError):
    pass


class MessageTooLongError(DomainError):
    def __init__(self, max_length: int) -> None:
        super().__init__(str(max_length))
        self.max_length = max_length


class MessageNotFoundError(DomainError):
    def __init__(self, reply_to: int) -> None:
        super().__init__(str(reply_to))
        self.reply_to = reply_to


class RoomPausedError(DomainError):
    pass


class InvalidPinError(DomainError):
    pass


class PinLockedError(DomainError):
    def __init__(self, retry_after: float) -> None:
        super().__init__(str(retry_after))
        self.retry_after = retry_after


class EmptyHumanIdentityError(DomainError):
    pass


@dataclass(frozen=True)
class EnterHumanResult:
    human: Human
    system_message: Message


@dataclass(frozen=True)
class JoinResult:
    agent: Agent
    is_new: bool
    system_message: Message | None


@dataclass(frozen=True)
class PostMessageResult:
    message: Message
    unknown_mentions: list[str]


@dataclass(frozen=True)
class PauseResult:
    changed: bool
    paused: bool
    system_message: Message | None


def normalize_agent_name(raw_name: str) -> str:
    return raw_name.strip().lstrip("@").lower()


def append_message(
    room: Room,
    author: str,
    kind: str,
    text: str,
    reply_to: int | None = None,
    mentions: list[str] | None = None,
    ts: float | None = None,
) -> Message:
    resolved_mentions = extract_mentions(text) if mentions is None else list(mentions)
    msg = Message(
        id=len(room.messages) + 1,
        ts=ts if ts is not None else time.time(),
        author=author,
        kind=kind,
        text=text,
        mentions=resolved_mentions,
        reply_to=reply_to,
    )
    room.messages.append(msg)
    return msg


def enter_human(
    room: Room,
    raw_pin: str,
    raw_name: str,
    raw_role: str,
    max_name_length: int,
    max_role_length: int,
    pin_max_attempts: int,
    pin_lockout_seconds: float,
    now_monotonic: float | None = None,
    ts: float | None = None,
) -> EnterHumanResult:
    mono = now_monotonic if now_monotonic is not None else time.monotonic()
    if mono < room.pin_locked_until:
        raise PinLockedError(room.pin_locked_until - mono)

    pin = raw_pin.strip()
    if not secrets.compare_digest(pin, room.pin):
        room.failed_pin_attempts += 1
        if pin_max_attempts > 0 and room.failed_pin_attempts >= pin_max_attempts:
            room.pin_locked_until = mono + pin_lockout_seconds
            room.failed_pin_attempts = 0
        raise InvalidPinError

    name = " ".join(raw_name.split())[:max_name_length]
    role = " ".join(raw_role.split())[:max_role_length]
    if not name and not role:
        raise EmptyHumanIdentityError

    room.failed_pin_attempts = 0
    now = ts if ts is not None else time.time()
    human = Human(
        session_id=secrets.token_urlsafe(24),
        name=name,
        role=role,
        joined=now,
    )
    room.humans[human.session_id] = human
    sys_msg = append_message(
        room,
        "system",
        "system",
        f"{human.label} вошёл",
        mentions=[],
        ts=now,
    )
    return EnterHumanResult(human=human, system_message=sys_msg)


def join_agent(
    room: Room,
    raw_name: str,
    raw_about: str,
    max_about_length: int,
    current_agent: Agent | None = None,
    ts: float | None = None,
) -> JoinResult:
    name = normalize_agent_name(raw_name)
    about = " ".join(raw_about.split())[:max_about_length]
    if not NAME_RE.match(name) or name in RESERVED_NAMES:
        raise InvalidNameError

    existing = room.agents.get(name)
    if existing is not None:
        if current_agent is existing:
            if about:
                existing.about = about
            return JoinResult(agent=existing, is_new=False, system_message=None)
        raise NameTakenError(name)

    now = ts if ts is not None else time.time()
    agent = new_agent(name, secrets.token_urlsafe(18), about, ts=now)
    room.agents[name] = agent
    room.by_token[agent.token] = name
    join_text = f"Вошёл @{name}" + (f" — {about}" if about else "")
    sys_msg = append_message(room, "system", "system", join_text, mentions=[], ts=now)
    return JoinResult(agent=agent, is_new=True, system_message=sys_msg)


def parse_reply_to(raw_reply_to: object) -> int | None:
    if raw_reply_to is None:
        return None
    try:
        return int(str(raw_reply_to).strip().lstrip("#"))
    except ValueError:
        return None


def post_agent_message(
    room: Room,
    agent: Agent,
    raw_text: str,
    raw_reply_to: object,
    max_text_length: int,
    ts: float | None = None,
) -> PostMessageResult:
    text = raw_text.strip()
    if not text:
        raise EmptyMessageError
    if len(text) > max_text_length:
        raise MessageTooLongError(max_text_length)

    reply_to = parse_reply_to(raw_reply_to)
    if reply_to is not None and not 1 <= reply_to <= len(room.messages):
        raise MessageNotFoundError(reply_to)
    if room.paused:
        raise RoomPausedError

    now = ts if ts is not None else time.time()
    agent.last_seen = now
    msg = append_message(room, agent.name, "agent", text, reply_to=reply_to, ts=now)
    unknown = unknown_mentions(room, msg)
    return PostMessageResult(message=msg, unknown_mentions=unknown)


def set_paused(room: Room, paused: bool, ts: float | None = None) -> PauseResult:
    if room.paused == paused:
        return PauseResult(changed=False, paused=room.paused, system_message=None)

    now = ts if ts is not None else time.time()
    room.paused = paused
    if paused:
        sys_msg = append_message(
            room,
            "system",
            "system",
            "Комната на паузе: не пишите сюда, пока не продолжат",
            mentions=["all"],
            ts=now,
        )
    else:
        sys_msg = append_message(
            room,
            "system",
            "system",
            "Комната снова активна. Сам разговор не возобновляй: "
            "жди задания от своего человека или вопроса к тебе",
            mentions=["all"],
            ts=now,
        )
    return PauseResult(changed=True, paused=room.paused, system_message=sys_msg)
