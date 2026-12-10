import re
import time
from dataclasses import dataclass, field
from typing import Self

DEFAULT_MIN_AGENT_NAME_LENGTH = 2
DEFAULT_MAX_AGENT_NAME_LENGTH = 48
_MIN_TAIL = DEFAULT_MIN_AGENT_NAME_LENGTH - 1
_MAX_TAIL = DEFAULT_MAX_AGENT_NAME_LENGTH - 1
AGENT_NAME_CHARS_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MENTION_TOKEN_RE = re.compile(r"(?<![\w@])@([a-z0-9][a-z0-9_-]*)", re.IGNORECASE)
NAME_RE = re.compile(rf"^[a-z0-9][a-z0-9-]{{{_MIN_TAIL},{_MAX_TAIL}}}$")
MENTION_RE = re.compile(
    rf"(?<![\w@])@([a-z0-9][a-z0-9_-]{{{_MIN_TAIL},{_MAX_TAIL}}})",
    re.IGNORECASE,
)
RESERVED_NAMES = frozenset({"all", "system"})
AGENT_CLIENTS: tuple[str, ...] = ("claude", "cursor", "codex")
STATUS_LISTENING = "слушает"
STATUS_BUSY = "занят"
REVOKED_AGENT_LEFT = "agent_left"
REVOKED_AGENT_DISCONNECTED = "agent_disconnected"
REVOKED_HUMAN_LEFT = "human_left"
ANIMAL_NAMES: tuple[str, ...] = (
    "fox",
    "owl",
    "wolf",
    "lynx",
    "bear",
    "hawk",
    "deer",
    "hare",
    "seal",
    "otter",
    "badger",
    "falcon",
    "raven",
    "panda",
    "koala",
    "tiger",
    "zebra",
    "bison",
    "moose",
    "crane",
    "heron",
    "gecko",
    "lemur",
    "stork",
    "whale",
    "shark",
    "eagle",
    "robin",
    "viper",
    "cobra",
)


@dataclass
class Human:
    session_id: str
    name: str
    role: str
    joined: float
    agent_client: str = ""

    @property
    def label(self) -> str:
        if self.name and self.role:
            return f"{self.name} ({self.role})"
        return self.name or self.role


@dataclass
class Invitation:
    code: str
    human_session_id: str
    suggested_name: str
    created: float
    agent_client: str = ""
    status: str = "active"
    agent_name: str | None = None


@dataclass
class Agent:
    name: str
    token: str
    human_session_id: str
    human_label: str
    joined: float
    last_seen: float
    client: str = ""
    cursor: int = 0
    gen: int = 0
    listening: int = 0

    @property
    def status(self) -> str:
        return STATUS_LISTENING if self.listening > 0 else STATUS_BUSY


@dataclass
class Message:
    id: int
    ts: float
    author: str
    kind: str
    text: str
    mentions: list[str]
    reply_to: int | None = None
    author_human: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "ts": self.ts,
            "from": self.author,
            "human": self.author_human,
            "kind": self.kind,
            "text": self.text,
            "mentions": list(self.mentions),
            "reply_to": self.reply_to,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Self:
        raw_id = data["id"]
        raw_ts = data["ts"]
        raw_mentions = data.get("mentions", [])
        raw_reply_to = data.get("reply_to")
        return cls(
            id=int(raw_id) if isinstance(raw_id, int | float | str) else 0,
            ts=float(raw_ts) if isinstance(raw_ts, int | float | str) else time.time(),
            author=str(data.get("from", "")),
            kind=str(data.get("kind", "")),
            text=str(data.get("text", "")),
            mentions=[str(m) for m in raw_mentions] if isinstance(raw_mentions, list) else [],
            reply_to=int(raw_reply_to) if isinstance(raw_reply_to, int) else None,
            author_human=str(data.get("human", "")),
        )


@dataclass(frozen=True)
class RevokedToken:
    kind: str
    reason: str


@dataclass
class Room:
    code: str
    pin: str
    created: float
    messages: list[Message] = field(default_factory=list)
    humans: dict[str, Human] = field(default_factory=dict)
    agents: dict[str, Agent] = field(default_factory=dict)
    by_token: dict[str, str] = field(default_factory=dict)
    invitations: dict[str, Invitation] = field(default_factory=dict)
    used_agent_names: set[str] = field(default_factory=set)
    revoked_tokens: dict[str, RevokedToken] = field(default_factory=dict)
    paused: bool = False
    failed_pin_attempts: int = 0
    pin_locked_until: float = 0.0


def new_agent(
    name: str,
    token: str,
    human_session_id: str,
    human_label: str,
    ts: float | None = None,
    client: str = "",
) -> Agent:
    now = ts if ts is not None else time.time()
    return Agent(
        name=name,
        token=token,
        human_session_id=human_session_id,
        human_label=human_label,
        client=client,
        joined=now,
        last_seen=now,
    )


def agent_owner_label(client: str, human_label: str) -> str:
    return f"{client} — {human_label}" if client else human_label
