import secrets
import time
from dataclasses import dataclass

from agent_room.domain.delivery import busy_recipients, extract_mentions, unknown_mentions
from agent_room.domain.models import (
    AGENT_CLIENTS,
    AGENT_NAME_CHARS_RE,
    ANIMAL_NAMES,
    DEFAULT_MAX_AGENT_NAME_LENGTH,
    DEFAULT_MIN_AGENT_NAME_LENGTH,
    RESERVED_NAMES,
    REVOKED_AGENT_DISCONNECTED,
    REVOKED_AGENT_LEFT,
    REVOKED_HUMAN_LEFT,
    Agent,
    Human,
    Invitation,
    Message,
    RevokedToken,
    Room,
    agent_owner_label,
    new_agent,
)


class DomainError(Exception):
    pass


class InvalidNameError(DomainError):
    def __init__(
        self,
        min_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
        max_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
    ) -> None:
        super().__init__(f"{min_length}-{max_length}")
        self.min_length = min_length
        self.max_length = max_length


class NameTakenError(DomainError):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class AgentNotFoundError(DomainError):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class HumanAlreadyHasAgentError(DomainError):
    def __init__(self, agent_name: str) -> None:
        super().__init__(agent_name)
        self.agent_name = agent_name


class InvitationNotFoundError(DomainError):
    pass


class InvitationReplacedError(DomainError):
    pass


class InvitationUsedError(DomainError):
    pass


class InvitationHumanMissingError(DomainError):
    pass


class ForeignInvitationError(DomainError):
    def __init__(self, agent_name: str) -> None:
        super().__init__(agent_name)
        self.agent_name = agent_name


class CannotRenameAgentError(DomainError):
    def __init__(self, agent_name: str) -> None:
        super().__init__(agent_name)
        self.agent_name = agent_name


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


class InvalidAgentClientError(DomainError):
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
    busy_recipients: list[str]


@dataclass(frozen=True)
class PauseResult:
    changed: bool
    paused: bool
    system_message: Message | None


@dataclass(frozen=True)
class AgentRemovedResult:
    agent_name: str
    reason: str
    system_message: Message


@dataclass(frozen=True)
class HumanLeftResult:
    human_label: str
    agent_name: str | None
    agent_reason: str | None
    system_message: Message
    room_empty: bool


def is_room_empty(room: Room) -> bool:
    return not room.humans and not room.agents


def normalize_agent_name(raw_name: str) -> str:
    return raw_name.strip().lstrip("@").lower()


def validate_agent_client(raw_client: str) -> str:
    client = raw_client.strip().lower()
    if client not in AGENT_CLIENTS:
        raise InvalidAgentClientError
    return client


def validate_agent_name(
    raw_name: str,
    *,
    min_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
) -> str:
    name = normalize_agent_name(raw_name)
    if (
        not (min_length <= len(name) <= max_length)
        or not AGENT_NAME_CHARS_RE.match(name)
        or name in RESERVED_NAMES
    ):
        raise InvalidNameError(min_length, max_length)
    return name


def agent_of_human(room: Room, human_session_id: str) -> Agent | None:
    for agent in room.agents.values():
        if agent.human_session_id == human_session_id:
            return agent
    return None


def suggest_agent_name(
    room: Room,
    exclude_session_id: str | None = None,
    *,
    min_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
) -> str:
    occupied = room.used_agent_names | set(room.agents)
    animals = [a for a in ANIMAL_NAMES if min_length <= len(a) <= max_length] or list(ANIMAL_NAMES)
    pending = {
        inv.suggested_name
        for inv in room.invitations.values()
        if inv.status == "active"
        and inv.human_session_id in room.humans
        and inv.human_session_id != exclude_session_id
    }
    for animal in animals:
        if animal not in occupied and animal not in pending:
            return animal
    for animal in animals:
        if animal not in occupied:
            return animal
    suffix = 2
    while True:
        candidates = [f"{animal}-{suffix}" for animal in ANIMAL_NAMES]
        fitting = [c for c in candidates if min_length <= len(c) <= max_length]
        for candidate in fitting or candidates:
            if candidate not in occupied:
                return candidate
        suffix += 1


def append_message(
    room: Room,
    author: str,
    kind: str,
    text: str,
    reply_to: int | None = None,
    mentions: list[str] | None = None,
    ts: float | None = None,
    author_human: str = "",
    min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
) -> Message:
    resolved_mentions = (
        extract_mentions(
            text,
            min_name_length=min_name_length,
            max_name_length=max_name_length,
        )
        if mentions is None
        else list(mentions)
    )
    msg = Message(
        id=len(room.messages) + 1,
        ts=ts if ts is not None else time.time(),
        author=author,
        kind=kind,
        text=text,
        mentions=resolved_mentions,
        reply_to=reply_to,
        author_human=author_human,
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
    raw_agent_client: str = "",
) -> EnterHumanResult:
    mono = now_monotonic if now_monotonic is not None else time.monotonic()
    if mono < room.pin_locked_until:
        raise PinLockedError(room.pin_locked_until - mono)

    pin = raw_pin.strip()
    if not (pin.isascii() and secrets.compare_digest(pin, room.pin)):
        room.failed_pin_attempts += 1
        if pin_max_attempts > 0 and room.failed_pin_attempts >= pin_max_attempts:
            room.pin_locked_until = mono + pin_lockout_seconds
            room.failed_pin_attempts = 0
        raise InvalidPinError

    name = " ".join(raw_name.split())[:max_name_length]
    role = " ".join(raw_role.split())[:max_role_length]
    if not name and not role:
        raise EmptyHumanIdentityError
    agent_client = validate_agent_client(raw_agent_client)

    room.failed_pin_attempts = 0
    now = ts if ts is not None else time.time()
    human = Human(
        session_id=secrets.token_urlsafe(24),
        name=name,
        role=role,
        joined=now,
        agent_client=agent_client,
    )
    room.humans[human.session_id] = human
    sys_msg = append_message(
        room,
        "system",
        "system",
        f"Вошёл человек: {human.label}",
        mentions=[],
        ts=now,
    )
    return EnterHumanResult(human=human, system_message=sys_msg)


def create_invitation(
    room: Room,
    human: Human,
    raw_name: str = "",
    ts: float | None = None,
    min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
    raw_agent_client: str = "",
) -> Invitation:
    existing_agent = agent_of_human(room, human.session_id)
    if existing_agent is not None:
        raise HumanAlreadyHasAgentError(existing_agent.name)
    agent_client = validate_agent_client(raw_agent_client or human.agent_client)

    if raw_name.strip():
        suggested_name = validate_agent_name(
            raw_name,
            min_length=min_name_length,
            max_length=max_name_length,
        )
        if suggested_name in room.agents or suggested_name in room.used_agent_names:
            raise NameTakenError(suggested_name)
    else:
        suggested_name = validate_agent_name(
            suggest_agent_name(
                room,
                exclude_session_id=human.session_id,
                min_length=min_name_length,
                max_length=max_name_length,
            ),
            min_length=min_name_length,
            max_length=max_name_length,
        )

    for inv in room.invitations.values():
        if inv.human_session_id == human.session_id and inv.status == "active":
            inv.status = "replaced"

    now = ts if ts is not None else time.time()
    invitation = Invitation(
        code=secrets.token_urlsafe(18),
        human_session_id=human.session_id,
        suggested_name=suggested_name,
        created=now,
        agent_client=agent_client,
    )
    human.agent_client = agent_client
    room.invitations[invitation.code] = invitation
    return invitation


def inspect_invitation(room: Room, invite_code: str) -> tuple[Invitation, Human]:
    inv = room.invitations.get(invite_code)
    if inv is None:
        raise InvitationNotFoundError
    if inv.status == "replaced":
        raise InvitationReplacedError
    if inv.status == "used":
        raise InvitationUsedError
    human = room.humans.get(inv.human_session_id)
    if human is None:
        raise InvitationHumanMissingError
    return inv, human


def join_by_invitation(
    room: Room,
    invite_code: str,
    raw_name: str = "",
    current_agent: Agent | None = None,
    ts: float | None = None,
    min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
) -> JoinResult:
    inv = room.invitations.get(invite_code)
    if inv is None:
        raise InvitationNotFoundError
    if inv.status == "replaced":
        raise InvitationReplacedError
    if inv.status == "used":
        if current_agent is None:
            raise InvitationUsedError
        if current_agent.name != inv.agent_name:
            raise ForeignInvitationError(current_agent.name)
        if raw_name.strip() and normalize_agent_name(raw_name) != current_agent.name:
            raise CannotRenameAgentError(current_agent.name)
        return JoinResult(agent=current_agent, is_new=False, system_message=None)

    if current_agent is not None:
        raise CannotRenameAgentError(current_agent.name)

    human = room.humans.get(inv.human_session_id)
    if human is None:
        raise InvitationHumanMissingError
    existing_agent = agent_of_human(room, human.session_id)
    if existing_agent is not None:
        raise HumanAlreadyHasAgentError(existing_agent.name)

    name = (
        validate_agent_name(
            raw_name,
            min_length=min_name_length,
            max_length=max_name_length,
        )
        if raw_name.strip()
        else inv.suggested_name
    )
    if name in room.agents or name in room.used_agent_names:
        raise NameTakenError(name)

    now = ts if ts is not None else time.time()
    agent = new_agent(
        name=name,
        token=secrets.token_urlsafe(18),
        human_session_id=human.session_id,
        human_label=agent_owner_label(inv.agent_client, human.label),
        ts=now,
        client=inv.agent_client,
    )
    room.agents[name] = agent
    room.by_token[agent.token] = name
    room.used_agent_names.add(name)
    inv.status = "used"
    inv.agent_name = name
    sys_msg = append_message(
        room,
        "system",
        "system",
        f"@{name} вошёл — {agent.human_label}",
        mentions=["all"],
        ts=now,
    )
    agent.cursor = len(room.messages)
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
    min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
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
    msg = append_message(
        room,
        agent.name,
        "agent",
        text,
        reply_to=reply_to,
        ts=now,
        author_human=agent.human_label,
        min_name_length=min_name_length,
        max_name_length=max_name_length,
    )
    unknown = unknown_mentions(room, msg)
    busy = busy_recipients(room, msg)
    return PostMessageResult(message=msg, unknown_mentions=unknown, busy_recipients=busy)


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
            "Комната на паузе",
            mentions=["all"],
            ts=now,
        )
    else:
        sys_msg = append_message(
            room,
            "system",
            "system",
            "Комната снова активна",
            mentions=["all"],
            ts=now,
        )
    return PauseResult(changed=True, paused=room.paused, system_message=sys_msg)


def _remove_agent(
    room: Room,
    agent: Agent,
    kind: str,
    reason: str,
    announcement: str,
    ts: float | None = None,
) -> AgentRemovedResult:
    now = ts if ts is not None else time.time()
    room.agents.pop(agent.name, None)
    room.by_token.pop(agent.token, None)
    room.used_agent_names.add(agent.name)
    room.revoked_tokens[agent.token] = RevokedToken(kind=kind, reason=reason)
    sys_msg = append_message(
        room,
        "system",
        "system",
        announcement,
        mentions=["all"],
        ts=now,
    )
    return AgentRemovedResult(
        agent_name=agent.name,
        reason=reason,
        system_message=sys_msg,
    )


def leave_agent(
    room: Room,
    agent: Agent,
    ts: float | None = None,
) -> AgentRemovedResult:
    return _remove_agent(
        room,
        agent,
        kind=REVOKED_AGENT_LEFT,
        reason="Ты вышел из комнаты.",
        announcement=f"@{agent.name} вышел",
        ts=ts,
    )


def disconnect_agent(
    room: Room,
    human: Human,
    raw_agent_name: str,
    ts: float | None = None,
) -> AgentRemovedResult:
    name = normalize_agent_name(raw_agent_name)
    agent = room.agents.get(name)
    if agent is None:
        raise AgentNotFoundError(name)
    return _remove_agent(
        room,
        agent,
        kind=REVOKED_AGENT_DISCONNECTED,
        reason=f"Тебя отключил человек: {human.label}.",
        announcement=f"@{agent.name} отключён: {human.label}",
        ts=ts,
    )


def leave_human(
    room: Room,
    human: Human,
    ts: float | None = None,
) -> HumanLeftResult:
    now = ts if ts is not None else time.time()
    room.humans.pop(human.session_id, None)
    agent = agent_of_human(room, human.session_id)
    if agent is not None:
        removed = _remove_agent(
            room,
            agent,
            kind=REVOKED_HUMAN_LEFT,
            reason="Твой человек вышел из комнаты.",
            announcement=f"@{agent.name} вышел вместе с человеком: {human.label}",
            ts=now,
        )
        return HumanLeftResult(
            human_label=human.label,
            agent_name=removed.agent_name,
            agent_reason=removed.reason,
            system_message=removed.system_message,
            room_empty=is_room_empty(room),
        )
    sys_msg = append_message(
        room,
        "system",
        "system",
        f"Вышел человек: {human.label}",
        mentions=[],
        ts=now,
    )
    return HumanLeftResult(
        human_label=human.label,
        agent_name=None,
        agent_reason=None,
        system_message=sys_msg,
        room_empty=is_room_empty(room),
    )
