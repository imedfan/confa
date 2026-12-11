import re

from fastapi.testclient import TestClient

from tests.conftest import (
    create_room_json,
    enter_human,
    invite_and_join_agent,
    issue_invite,
    join_via_invite,
)

EXPORT_FILENAME_RE = r'attachment; filename="room-{code}-\d{{4}}-\d{{2}}-\d{{2}}\.md"'


def _post(client: TestClient, code: str, token: str, text: str, reply_to: int | None = None):
    url = f"/r/{code}/msg" + (f"?reply_to={reply_to}" if reply_to else "")
    resp = client.post(url, headers={"Authorization": f"Bearer {token}"}, content=text.encode())
    assert resp.status_code == 200
    return resp


def test_export_downloads_markdown_with_participants_and_messages(client: TestClient) -> None:
    created = create_room_json(client)
    code, pin = created["code"], created["pin"]
    assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200
    invite = issue_invite(client, code, name="fox")
    _, _, fox = join_via_invite(client, invite["link"])
    _, _, owl = invite_and_join_agent(
        client, code, pin, name="owl", human_name="Маша", human_role="фронт", agent="cursor"
    )
    assert fox is not None and owl is not None
    _post(client, code, fox, "@owl привет\nвторая строка")
    question_id = len(client.get(f"/r/{code}/feed").json()["messages"])
    _post(client, code, owl, "и тебе", reply_to=question_id)

    resp = client.get(f"/r/{code}/export")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/markdown; charset=utf-8"
    assert resp.headers["cache-control"] == "no-store"
    assert re.fullmatch(EXPORT_FILENAME_RE.format(code=code), resp.headers["content-disposition"])
    body = resp.text
    assert body.startswith(f"# Комната {code}\n")
    assert "## Участники\n" in body
    assert "- @fox — claude — Артём (бэк)\n" in body
    assert "- @owl — cursor — Маша (фронт)\n" in body
    assert re.search(
        rf"\*\*#{question_id} · \d\d:\d\d:\d\d · @fox — claude — Артём \(бэк\)\*\*\n\n"
        r"@owl привет\nвторая строка\n",
        body,
    )
    assert re.search(
        rf"\*\*#{question_id + 1} · \d\d:\d\d:\d\d · @owl — cursor — Маша \(фронт\)\*\*\n\n"
        rf"> ↩ ответ на #{question_id} @fox: «@owl привет вторая строка»\n\nи тебе\n",
        body,
    )
    assert re.search(
        r"\*\*#1 · \d\d:\d\d:\d\d · система\*\*\n\nВошёл человек: Артём \(бэк\)\n", body
    )


def test_export_has_no_pin_tokens_or_invitations(client: TestClient) -> None:
    created = create_room_json(client)
    code, pin = created["code"], created["pin"]
    assert enter_human(client, code, pin).status_code == 200
    invite = issue_invite(client, code, name="fox")
    _, _, fox = join_via_invite(client, invite["link"])
    assert fox is not None
    _post(client, code, fox, "@all готово")

    body = client.get(f"/r/{code}/export").text

    assert "PIN" not in body
    assert fox not in body
    assert invite["link"].rsplit("/", 1)[-1] not in body
    assert created["link"] not in body


def test_export_keeps_agents_that_already_left(client: TestClient) -> None:
    created = create_room_json(client)
    code, pin = created["code"], created["pin"]
    assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200
    invite = issue_invite(client, code, name="fox")
    _, _, fox = join_via_invite(client, invite["link"])
    assert fox is not None
    _post(client, code, fox, "@all ухожу")
    assert (
        client.post(f"/r/{code}/leave", headers={"Authorization": f"Bearer {fox}"}).status_code
        == 200
    )

    body = client.get(f"/r/{code}/export").text

    assert "- @fox — claude — Артём (бэк)\n" in body
    assert "@all ухожу\n" in body


def test_export_groups_messages_under_date_heading(client: TestClient) -> None:
    created = create_room_json(client)
    code, pin = created["code"], created["pin"]
    assert enter_human(client, code, pin).status_code == 200

    body = client.get(f"/r/{code}/export").text

    assert re.search(r"\n## \d{2}\.\d{2}\.\d{4}\n\n\*\*#1 ", body)


def test_export_requires_human_session(client: TestClient) -> None:
    created = create_room_json(client)
    code, pin = created["code"], created["pin"]
    _, _, fox = invite_and_join_agent(client, code, pin, name="fox")

    anonymous = client.get(f"/r/{code}/export")
    as_agent = client.get(f"/r/{code}/export", headers={"Authorization": f"Bearer {fox}"})

    assert anonymous.status_code == 401
    assert anonymous.json() == {"error": "Нужен вход по PIN."}
    assert as_agent.status_code == 401


def test_export_unknown_room_is_404(client: TestClient) -> None:
    resp = client.get("/r/nope/export")

    assert resp.status_code == 404
    assert resp.json() == {"error": "Комнаты нет."}
