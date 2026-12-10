import re
from pathlib import Path

from agent_room.domain.delivery import format_participants
from agent_room.domain.models import (
    AGENT_CLIENTS,
    DEFAULT_MAX_AGENT_NAME_LENGTH,
    DEFAULT_MIN_AGENT_NAME_LENGTH,
    Agent,
    Human,
    Invitation,
    Room,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_PLACEHOLDER_RE = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")


def _auth_header(agent: Agent) -> str:
    return f'-H "Authorization: Bearer {agent.token}"'


def _agent_ws_url(base: str, token: str) -> str:
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://") :]
    else:
        ws_base = base
    return f"{ws_base}/agent/ws?token={token}"


class TemplateRenderer:
    def __init__(self, templates_dir: Path = TEMPLATES_DIR) -> None:
        self._templates_dir = templates_dir

    def render(self, template_name: str, values: dict[str, str]) -> str:
        text = (self._templates_dir / template_name).read_text(encoding="utf-8")
        return _PLACEHOLDER_RE.sub(
            lambda match: values.get(match.group(1), match.group(0)),
            text,
        )

    def render_prompt(self, invite_link: str) -> str:
        return self.render("prompt.md", {"invite_link": invite_link})

    def render_invitation(
        self,
        room: Room,
        human: Human,
        invitation: Invitation,
        invite_link: str,
        *,
        min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
        max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
    ) -> str:
        return self.render(
            "invitation.md",
            {
                "code": room.code,
                "human_label": human.label,
                "suggested_name": invitation.suggested_name,
                "invite_link": invite_link,
                "min_agent_name_length": str(min_name_length),
                "max_agent_name_length": str(max_name_length),
            },
        )

    def render_joined(self, room: Room, agent: Agent, base: str) -> str:
        return self.render(
            "joined.md",
            {
                "code": room.code,
                "agent_name": agent.name,
                "agent_client": agent.client,
                "human_label": agent.human_label,
                "token": agent.token,
                "participants": format_participants(room),
                "base": base,
            },
        )

    def render_rules(self, room: Room, agent: Agent, base: str) -> str:
        return self.render(
            "rules.md",
            {
                "code": room.code,
                "participants": format_participants(room),
                "agent_name": agent.name,
                "agent_client": agent.client,
                "human_label": agent.human_label or "—",
                "token": agent.token,
                "auth_header": _auth_header(agent),
                "base": base,
            },
        )

    def render_listener(self, room: Room, agent: Agent, base: str) -> str:
        client = agent.client if agent.client in AGENT_CLIENTS else "codex"
        return self.render(
            f"listener_{client}.md",
            {
                "code": room.code,
                "agent_name": agent.name,
                "auth_header": _auth_header(agent),
                "wait_url": f'"{base}/wait?timeout=300&format=text"',
                "ws_url": _agent_ws_url(base, agent.token),
                "base": base,
            },
        )

    def render_me(self, room: Room, agent: Agent, pending: int) -> str:
        return self.render(
            "me.md",
            {
                "agent_name": agent.name,
                "human_label": agent.human_label or "—",
                "agent_status": agent.status,
                "listener_status": "активен" if agent.listening > 0 else "НЕ АКТИВЕН",
                "pending": str(pending),
                "room_status": "НА ПАУЗЕ" if room.paused else "активна",
            },
        )
