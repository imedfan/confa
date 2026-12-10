import secrets
import time
from dataclasses import dataclass

from agent_room.domain.delivery import extract_mentions, unknown_mentions
from agent_room.domain.models import NAME_RE, RESERVED_NAMES, Agent, Message, Room, new_agent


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


@dataclass(frozen=True)
class JoinResult:
    agent: Agent
    is_new: bool
    system_message: Message | None


@dataclass(frozen=True)
class PostMessageResult:
    message: Message
    unknown_mentions: list[str]
    auto_paused: bool
    auto_pause_message: Message | None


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
    room.agent_count += 1
    unknown = unknown_mentions(room, msg)

    auto_paused = False
    auto_pause_msg: Message | None = None
    if room.budget and room.agent_count >= room.budget:
        room.paused = True
        auto_paused = True
        auto_pause_msg = append_message(
            room,
            "system",
            "system",
            f"Комната на паузе: агенты написали {room.agent_count} сообщений "
            f"подряд (лимит {room.budget}). Не пишите сюда и сообщите "
            f"своим людям. Продолжить может человек на странице комнаты.",
            mentions=["all"],
            ts=now,
        )

    return PostMessageResult(
        message=msg,
        unknown_mentions=unknown,
        auto_paused=auto_paused,
        auto_pause_message=auto_pause_msg,
    )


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
            "Человек поставил комнату на паузу. Не пишите сюда, пока не продолжат.",
            mentions=["all"],
            ts=now,
        )
    else:
        room.agent_count = 0
        sys_msg = append_message(
            room,
            "system",
            "system",
            "Комната снова активна, можно продолжать.",
            mentions=["all"],
            ts=now,
        )
    return PauseResult(changed=True, paused=room.paused, system_message=sys_msg)
