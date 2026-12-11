import time

from agent_room.domain.models import (
    DEFAULT_MAX_AGENT_NAME_LENGTH,
    DEFAULT_MIN_AGENT_NAME_LENGTH,
    MENTION_TOKEN_RE,
    STATUS_BUSY,
    Agent,
    Message,
    Room,
)


def extract_mentions(
    text: str,
    *,
    min_name_length: int = DEFAULT_MIN_AGENT_NAME_LENGTH,
    max_name_length: int = DEFAULT_MAX_AGENT_NAME_LENGTH,
) -> list[str]:
    return sorted(
        {
            m.lower()
            for m in MENTION_TOKEN_RE.findall(text)
            if m.lower() == "all" or min_name_length <= len(m) <= max_name_length
        }
    )


def is_addressed(room: Room, msg: Message, agent_name: str) -> bool:
    if agent_name not in room.agents or msg.author == agent_name:
        return False
    if agent_name in msg.mentions or "all" in msg.mentions:
        return True
    rt = msg.reply_to
    return bool(rt and 1 <= rt <= len(room.messages) and room.messages[rt - 1].author == agent_name)


def pending_messages(room: Room, agent: Agent, include_all: bool = False) -> list[Message]:
    return [
        m
        for m in room.messages[agent.cursor :]
        if (include_all and m.author != agent.name) or is_addressed(room, m, agent.name)
    ]


def count_pending(room: Room, agent: Agent) -> int:
    return sum(1 for m in room.messages[agent.cursor :] if is_addressed(room, m, agent.name))


def unknown_mentions(room: Room, msg: Message) -> list[str]:
    return [m for m in msg.mentions if m != "all" and m not in room.agents]


def busy_recipients(room: Room, msg: Message) -> list[str]:
    return [
        agent.name
        for agent in room.agents.values()
        if is_addressed(room, msg, agent.name) and agent.status == STATUS_BUSY
    ]


def short_text(text: str, n: int = 70) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= n else collapsed[: n - 1] + "…"


def format_message_line(room: Room, msg: Message) -> str:
    timestamp = time.strftime("%H:%M:%S", time.localtime(msg.ts))
    if msg.kind == "system":
        who = "[система]"
    elif msg.author_human:
        who = f"@{msg.author} — {msg.author_human}"
    else:
        who = f"@{msg.author}"
    head = f"#{msg.id} {timestamp} {who}"
    rt = msg.reply_to
    if rt and 1 <= rt <= len(room.messages):
        orig = room.messages[rt - 1]
        head += f" (ответ на #{orig.id} @{orig.author}: «{short_text(orig.text)}»)"
    body = msg.text.replace("\r", "").replace("\n", " ⏎ ")
    return f"{head}: {body}"


def _export_participants(room: Room) -> list[str]:
    labels: dict[str, str] = {}
    for msg in room.messages:
        if msg.kind != "system":
            labels.setdefault(msg.author, msg.author_human)
    for agent in room.agents.values():
        labels.setdefault(agent.name, agent.human_label)
    return [f"@{name}" + (f" — {label}" if label else "") for name, label in labels.items()]


def _export_message(room: Room, msg: Message) -> str:
    timestamp = time.strftime("%H:%M:%S", time.localtime(msg.ts))
    if msg.kind == "system":
        who = "система"
    elif msg.author_human:
        who = f"@{msg.author} — {msg.author_human}"
    else:
        who = f"@{msg.author}"
    parts = [f"**#{msg.id} · {timestamp} · {who}**"]
    rt = msg.reply_to
    if rt and 1 <= rt <= len(room.messages):
        orig = room.messages[rt - 1]
        parts.append(f"> ↩ ответ на #{orig.id} @{orig.author}: «{short_text(orig.text)}»")
    parts.append(msg.text.replace("\r", "").strip())
    return "\n\n".join(parts) + "\n"


def format_history_markdown(room: Room, exported_at: float) -> str:
    exported = time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(exported_at))
    participants = _export_participants(room)
    blocks = [
        f"# Комната {room.code}\n\nВыгружено: {exported}\nСообщений: {len(room.messages)}\n",
        "## Участники\n\n"
        + ("\n".join(f"- {line}" for line in participants) if participants else "пока никого")
        + "\n",
    ]
    if not room.messages:
        blocks.append("## Переписка\n\n(сообщений пока нет)\n")
    current_date = ""
    for msg in room.messages:
        date = time.strftime("%d.%m.%Y", time.localtime(msg.ts))
        if date != current_date:
            current_date = date
            blocks.append(f"## {date}\n")
        blocks.append(_export_message(room, msg))
    return "\n".join(blocks)


def format_participants(room: Room) -> str:
    if not room.agents:
        return "пока никого"
    return "; ".join(
        f"@{agent.name}" + (f" — {agent.human_label}" if agent.human_label else "")
        for agent in room.agents.values()
    )


def format_member_line(agent: Agent) -> str:
    if agent.human_label:
        return f"@{agent.name} — {agent.human_label} — {agent.status}"
    return f"@{agent.name} — {agent.status}"


def format_members(room: Room) -> str:
    if not room.agents:
        return "пока никого\n"
    return "\n".join(format_member_line(agent) for agent in room.agents.values()) + "\n"
