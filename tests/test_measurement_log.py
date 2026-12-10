import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from agent_room import Settings
from agent_room.__main__ import build_settings, parse_args
from tests.conftest import (
    create_room_json,
    enter_human,
    issue_invite,
    join_via_invite,
)


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    raw = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_default_writes_log_and_no_log_disables_files(make_app, tmp_path: Path) -> None:
    default_settings = build_settings(parse_args([]))
    assert default_settings == Settings(
        host="127.0.0.1",
        port=8787,
        public_url="",
        data_dir="room-data",
        log_enabled=True,
    )

    no_log_settings = build_settings(parse_args(["--no-log", "--data", str(tmp_path / "custom")]))
    assert no_log_settings.log_enabled is False
    assert no_log_settings.data_dir == str(tmp_path / "custom")

    default_dir = tmp_path / "default-logs"
    with TestClient(make_app(data_dir=str(default_dir))) as client:
        created = create_room_json(client)
        code = created["code"]
        assert (
            enter_human(client, code, created["pin"], name="Артём", role="бэк").status_code == 200
        )
        assert client.post(f"/r/{code}/exit").status_code == 200

    log_file = default_dir / f"{code}.jsonl"
    assert log_file.is_file()
    assert len(_read_jsonl(log_file)) >= 2

    disabled_dir = tmp_path / "no-log-dir"
    with TestClient(make_app(data_dir=str(disabled_dir), log_enabled=False)) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200
        inv = issue_invite(client, code, name="fox")
        status, _, token = join_via_invite(client, inv["link"])
        assert status == 200 and token is not None
        assert (
            client.get(
                f"/r/{code}/wait",
                params={"timeout": "0.02", "settle": "0", "format": "text"},
                headers={"Authorization": f"Bearer {token}"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {token}"},
                content="привет".encode(),
            ).status_code
            == 200
        )
        assert client.post(f"/r/{code}/pause").status_code == 200
        assert client.post(f"/r/{code}/resume").status_code == 200
        assert client.post(f"/r/{code}/exit").status_code == 200

    assert not disabled_dir.exists()

    existing_disabled_dir = tmp_path / "existing-no-log-dir"
    existing_disabled_dir.mkdir()
    with TestClient(make_app(data_dir=str(existing_disabled_dir), log_enabled=False)) as client:
        created = create_room_json(client)
        assert enter_human(client, created["code"], created["pin"]).status_code == 200
    assert list(existing_disabled_dir.iterdir()) == []


def test_journal_records_all_room_events_with_timestamps(make_app, tmp_path: Path) -> None:
    data_dir = tmp_path / "events-log"
    app = make_app(data_dir=str(data_dir))
    started_at = time.time() - 1.0

    with TestClient(app) as c1, TestClient(app) as c2:
        created = create_room_json(c1)
        code = created["code"]
        pin = created["pin"]

        assert enter_human(c1, code, pin, name="Артём", role="бэк").status_code == 200
        inv_fox = issue_invite(c1, code, name="fox")
        status, _, tok_fox = join_via_invite(c1, inv_fox["link"])
        assert status == 200 and tok_fox is not None

        assert enter_human(c2, code, pin, name="Ольга", role="фронт").status_code == 200
        inv_owl = issue_invite(c2, code, name="owl")
        status, _, tok_owl = join_via_invite(c2, inv_owl["link"])
        assert status == 200 and tok_owl is not None

        # Agent status transitions via HTTP /wait
        wait_resp = c1.get(
            f"/r/{code}/wait",
            params={"timeout": "0.02", "settle": "0", "format": "text"},
            headers={"Authorization": f"Bearer {tok_fox}"},
        )
        assert wait_resp.status_code == 200

        # Agent status transitions via WebSocket /agent/ws + message delivery
        with c2.websocket_connect(f"/r/{code}/agent/ws?token={tok_owl}&settle=0") as ws_owl:
            post_resp = c1.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {tok_fox}"},
                content="@owl проверь лимиты".encode(),
            )
            assert post_resp.status_code == 200
            delivered = ws_owl.receive_text()
            assert "@owl проверь лимиты" in delivered

        # Pause and resume
        assert c1.post(f"/r/{code}/pause").status_code == 200
        assert c2.post(f"/r/{code}/resume").status_code == 200

        # Agent leaves by command
        assert (
            c2.post(f"/r/{code}/leave", headers={"Authorization": f"Bearer {tok_owl}"}).status_code
            == 200
        )

        # Human 2 invites another agent, Human 1 disconnects it
        inv_wolf = issue_invite(c2, code, name="wolf")
        status, _, tok_wolf = join_via_invite(c2, inv_wolf["link"])
        assert status == 200 and tok_wolf is not None
        assert c1.post(f"/r/{code}/agents/wolf/disconnect").status_code == 200

        # Human 2 exits without agent, then Human 1 exits with fox -> room closes
        assert c2.post(f"/r/{code}/exit").status_code == 200
        exit_resp = c1.post(f"/r/{code}/exit")
        assert exit_resp.status_code == 200
        assert exit_resp.json()["room_closed"] is True

    finished_at = time.time() + 1.0
    events = _read_jsonl(data_dir / f"{code}.jsonl")
    assert events

    for ev in events:
        ts = ev.get("ts")
        assert isinstance(ts, int | float), f"missing numeric ts in {ev}"
        assert started_at <= ts <= finished_at, f"unexpected ts {ts} in {ev}"

    types = [ev["type"] for ev in events]
    assert types[0] == "room"
    assert events[0]["code"] == code
    assert types[-1] == "room_close"
    assert events[-1]["code"] == code

    human_enters = [ev for ev in events if ev["type"] == "human_enter"]
    assert [ev["label"] for ev in human_enters] == ["Артём (бэк)", "Ольга (фронт)"]

    joins = [ev for ev in events if ev["type"] == "join"]
    assert [(ev["name"], ev["human"]) for ev in joins] == [
        ("fox", "Артём (бэк)"),
        ("owl", "Ольга (фронт)"),
        ("wolf", "Ольга (фронт)"),
    ]

    agent_statuses = [(ev["name"], ev["status"]) for ev in events if ev["type"] == "agent_status"]
    assert ("fox", "слушает") in agent_statuses
    assert ("fox", "занят") in agent_statuses
    assert ("owl", "слушает") in agent_statuses
    assert ("owl", "занят") in agent_statuses

    agent_msgs = [ev for ev in events if ev["type"] == "msg" and ev.get("kind") == "agent"]
    assert any(
        ev.get("from") == "fox" and ev.get("text") == "@owl проверь лимиты" for ev in agent_msgs
    )

    assert "pause" in types
    assert "resume" in types

    leaves = [ev for ev in events if ev["type"] == "leave"]
    assert [ev["name"] for ev in leaves] == ["owl"]

    disconnects = [ev for ev in events if ev["type"] == "disconnect"]
    assert [(ev["name"], ev["by"]) for ev in disconnects] == [("wolf", "Артём (бэк)")]

    human_leaves = [ev for ev in events if ev["type"] == "human_leave"]
    assert [(ev["label"], ev["agent"]) for ev in human_leaves] == [
        ("Ольга (фронт)", None),
        ("Артём (бэк)", "fox"),
    ]


def test_journal_contains_no_tokens_invitations_or_pin(make_app, tmp_path: Path) -> None:
    data_dir = tmp_path / "no-secrets"
    app = make_app(data_dir=str(data_dir))

    with TestClient(app) as c1, TestClient(app) as c2:
        created = create_room_json(c1)
        code = created["code"]
        pin = created["pin"]

        enter1 = enter_human(c1, code, pin, name="Артём", role="бэк")
        assert enter1.status_code == 200
        session1 = c1.cookies.get("room_session")
        assert session1

        # Replaced invitation + used invitation
        inv_replaced = issue_invite(c1, code, name="fox")
        inv_used = issue_invite(c1, code, name="lynx")
        status, _, tok_lynx = join_via_invite(c1, inv_used["link"])
        assert status == 200 and tok_lynx is not None

        # Second human with unused active invitation
        enter2 = enter_human(c2, code, pin, name="Ольга", role="фронт")
        assert enter2.status_code == 200
        session2 = c2.cookies.get("room_session")
        assert session2
        inv_active = issue_invite(c2, code, name="owl")

        assert (
            c1.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {tok_lynx}"},
                content="обычное сообщение без секретов".encode(),
            ).status_code
            == 200
        )
        assert c2.post(f"/r/{code}/exit").status_code == 200
        assert c1.post(f"/r/{code}/exit").status_code == 200

    raw_log = (data_dir / f"{code}.jsonl").read_text(encoding="utf-8")
    events = _read_jsonl(data_dir / f"{code}.jsonl")
    assert events

    inv_secrets = [
        inv_replaced["link"].rsplit("/", 1)[-1],
        inv_used["link"].rsplit("/", 1)[-1],
        inv_active["link"].rsplit("/", 1)[-1],
    ]
    for secret in [tok_lynx, session1, session2, *inv_secrets]:
        assert secret not in raw_log

    forbidden_keys = {"token", "pin", "invite", "invite_code", "invitation", "session_id"}
    for ev in events:
        assert ev["type"] != "invite"
        assert not (forbidden_keys & set(ev.keys())), f"secret key in {ev}"
        for key, value in ev.items():
            if isinstance(value, str) and key != "code":
                assert pin not in value, f"PIN leaked in field {key}: {ev}"


def test_restart_does_not_restore_rooms_while_journal_files_remain(
    make_app,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "restart-check"
    app1 = make_app(data_dir=str(data_dir))

    with TestClient(app1) as c1:
        created = create_room_json(c1)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(c1, code, pin, name="Артём", role="бэк").status_code == 200
        human_cookie = c1.cookies.get("room_session")
        assert human_cookie

        inv = issue_invite(c1, code, name="fox")
        status, _, tok_fox = join_via_invite(c1, inv["link"])
        assert status == 200 and tok_fox is not None
        assert (
            c1.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {tok_fox}"},
                content="до перезапуска".encode(),
            ).status_code
            == 200
        )
        assert c1.post(f"/r/{code}/pause").status_code == 200

    log_file = data_dir / f"{code}.jsonl"
    assert log_file.is_file()
    saved_before_restart = log_file.read_text(encoding="utf-8")
    assert saved_before_restart.strip()

    app2 = make_app(data_dir=str(data_dir))
    with TestClient(app2) as c2:
        page = c2.get(f"/r/{code}")
        assert page.status_code == 404
        assert "Комнаты нет" in page.text
        assert "Создать новую" in page.text

        enter_after = enter_human(c2, code, pin, name="Артём", role="бэк")
        assert enter_after.status_code == 404
        assert enter_after.json() == {"error": "Комнаты нет."}

        me_after = c2.get(f"/r/{code}/me", headers={"Authorization": f"Bearer {tok_fox}"})
        assert me_after.status_code == 404
        assert me_after.text == "Комнаты нет.\n"

        history_after = c2.get(
            f"/r/{code}/history",
            headers={"Authorization": f"Bearer {tok_fox}"},
        )
        assert history_after.status_code == 404
        assert history_after.text == "Комнаты нет.\n"

        c2.cookies.set("room_session", human_cookie)
        feed_after = c2.get(f"/r/{code}/feed")
        assert feed_after.status_code == 404

    assert log_file.is_file()
    assert log_file.read_text(encoding="utf-8") == saved_before_restart
