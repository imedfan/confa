from pathlib import Path

from agent_room.domain.delivery import format_participants
from agent_room.domain.models import Agent, Human, Invitation, Room

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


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
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", value)
        return text

    def render_prompt(self, invite_link: str) -> str:
        return self.render("prompt.md", {"invite_link": invite_link})

    def render_invitation(
        self,
        room: Room,
        human: Human,
        invitation: Invitation,
        invite_link: str,
    ) -> str:
        return self.render(
            "invitation.md",
            {
                "code": room.code,
                "human_label": human.label,
                "suggested_name": invitation.suggested_name,
                "invite_link": invite_link,
            },
        )

    def render_joined(self, room: Room, agent: Agent, base: str) -> str:
        return self.render(
            "joined.md",
            {
                "code": room.code,
                "agent_name": agent.name,
                "human_label": agent.human_label,
                "token": agent.token,
                "participants": format_participants(room),
                "base": base,
            },
        )

    def render_rules(self, room: Room, agent: Agent, base: str) -> str:
        return self.render_cheat_sheet(room, agent, base)

    def render_cheat_sheet(self, room: Room, agent: Agent, base: str) -> str:
        auth_header = f'-H "Authorization: Bearer {agent.token}"'
        wait_url = f'"{base}/wait?timeout=300&format=text"'
        ws_url = _agent_ws_url(base, agent.token)
        return self.render(
            "cheat_sheet.md",
            {
                "code": room.code,
                "participants": format_participants(room),
                "agent_name": agent.name,
                "human_label": agent.human_label or "—",
                "token": agent.token,
                "auth_header": auth_header,
                "wait_url": wait_url,
                "ws_url": ws_url,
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
