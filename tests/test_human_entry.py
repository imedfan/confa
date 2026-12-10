import asyncio
import time

import httpx
from fastapi.testclient import TestClient

from tests.conftest import (
    TOKEN_RE,
    create_room_json,
    enter_human,
    invite_path_from_url,
    issue_invite,
    join_via_invite,
)

HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml"}


def _wrong_pin(pin: str) -> str:
    return "0000" if pin != "0000" else "9999"


def test_enter_with_pin_sets_cookie_and_refresh_skips_pin(make_app) -> None:
    app = make_app()
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]

        before_page = client.get(f"/r/{code}", headers=HTML_HEADERS)
        assert before_page.status_code == 200
        assert "text/html" in before_page.headers["content-type"]
        assert 'name="pin"' in before_page.text
        assert "/static/entry.js" in before_page.text
        assert "/static/view.js" not in before_page.text

        resp = enter_human(client, code, pin, name="Артём", role="бэк")
        assert resp.status_code == 200
        assert resp.json() == {
            "human": {
                "name": "Артём",
                "role": "бэк",
                "agent_client": "claude",
                "label": "Артём (бэк)",
            },
        }
        session_cookie = resp.cookies.get("room_session")
        assert session_cookie
        set_cookie = resp.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert f"Path=/r/{code}" in set_cookie

        refreshed = client.get(f"/r/{code}", headers=HTML_HEADERS)
        assert refreshed.status_code == 200
        assert "text/html" in refreshed.headers["content-type"]
        assert "/static/view.js" in refreshed.text
        assert 'name="pin"' not in refreshed.text

        with TestClient(app) as second_client:
            form_resp = second_client.post(
                f"/r/{code}/enter",
                data={"pin": pin, "name": "Ольга", "role": "фронт", "agent": "cursor"},
            )
            assert form_resp.status_code == 200
            second_cookie = form_resp.cookies.get("room_session")
            assert second_cookie
            assert second_cookie != session_cookie


def test_enter_rejects_missing_identity_wrong_pin_and_unknown_room(client: TestClient) -> None:
    missing = enter_human(client, "no-such-room", "1234", name="Ольга", role="фронт")
    assert missing.status_code == 404

    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]

    bad_pin = enter_human(client, code, _wrong_pin(pin), name="Ольга", role="фронт")
    assert bad_pin.status_code == 403
    assert "room_session" not in bad_pin.cookies

    for payload in (
        {"pin": pin, "name": "", "role": ""},
        {"pin": pin, "name": "   ", "role": "\t"},
        {"pin": pin},
        {"pin": pin, "name": None, "role": None},
    ):
        resp = client.post(f"/r/{code}/enter", json=payload)
        assert resp.status_code == 400
        assert "room_session" not in resp.cookies

    for agent in ("", "gemini"):
        no_client = enter_human(client, code, pin, name="Ольга", agent=agent)
        assert no_client.status_code == 400
        assert no_client.json() == {"error": "Выберите агента: claude, cursor или codex."}
        assert "room_session" not in no_client.cookies

    ok = enter_human(client, code, pin, name="Ольга", role="")
    assert ok.status_code == 200


def test_pin_lockout_after_threshold_and_recovery(make_app) -> None:
    app = make_app(pin_lockout_seconds=0.15)
    with TestClient(app) as client:
        room1 = create_room_json(client)
        room2 = create_room_json(client)
        wrong = _wrong_pin(room1["pin"])

        for _ in range(5):
            attempt = enter_human(client, room1["code"], wrong, name="Ольга", role="фронт")
            assert attempt.status_code == 403
            assert "room_session" not in attempt.cookies

        locked = enter_human(client, room1["code"], room1["pin"], name="Ольга", role="фронт")
        assert locked.status_code == 429
        assert "room_session" not in locked.cookies

        other_room = enter_human(client, room2["code"], room2["pin"], name="Артём", role="бэк")
        assert other_room.status_code == 200

        time.sleep(0.18)

        recovered = enter_human(client, room1["code"], room1["pin"], name="Ольга", role="фронт")
        assert recovered.status_code == 200
        assert recovered.cookies.get("room_session")

    custom_app = make_app(pin_max_attempts=2, pin_lockout_seconds=0.1)
    with TestClient(custom_app) as client:
        room = create_room_json(client)
        wrong = _wrong_pin(room["pin"])
        assert enter_human(client, room["code"], wrong, name="Артём", role="").status_code == 403
        assert enter_human(client, room["code"], wrong, name="Артём", role="").status_code == 403
        assert (
            enter_human(client, room["code"], room["pin"], name="Артём", role="").status_code == 429
        )
        time.sleep(0.12)
        assert (
            enter_human(client, room["code"], room["pin"], name="Артём", role="").status_code == 200
        )


def test_human_labels_and_duplicate_names(make_app) -> None:
    app = make_app()
    with TestClient(app) as c1:
        created = create_room_json(c1)
        code = created["code"]
        pin = created["pin"]

        r1 = enter_human(c1, code, pin, name="  Артём ", role=" бэк ")
        assert r1.status_code == 200
        assert r1.json()["human"]["label"] == "Артём (бэк)"

        with TestClient(app) as c2:
            r2 = enter_human(c2, code, pin, name="Артём", role="")
            assert r2.status_code == 200
            assert r2.json()["human"]["label"] == "Артём"

        with TestClient(app) as c3:
            r3 = enter_human(c3, code, pin, name="", role="бэк")
            assert r3.status_code == 200
            assert r3.json()["human"]["label"] == "бэк"

        with TestClient(app) as c4:
            r4 = enter_human(c4, code, pin, name="Артём", role="бэк")
            assert r4.status_code == 200
            assert r4.json()["human"]["label"] == "Артём (бэк)"
            assert r4.cookies.get("room_session") != r1.cookies.get("room_session")

        feed = c1.get(f"/r/{code}/feed")
        assert feed.status_code == 200
        data = feed.json()
        assert data["me"]["label"] == "Артём (бэк)"
        assert [h["label"] for h in data["humans"]] == [
            "Артём (бэк)",
            "Артём",
            "бэк",
            "Артём (бэк)",
        ]


def test_feed_and_actions_rejected_without_valid_room_session(make_app) -> None:
    app = make_app()
    with TestClient(app) as client:
        r1 = create_room_json(client)
        r2 = create_room_json(client)

        assert client.get(f"/r/{r1['code']}/feed").status_code == 401
        assert client.post(f"/r/{r1['code']}/pause").status_code == 401
        assert client.post(f"/r/{r1['code']}/resume").status_code == 401
        assert client.post(f"/r/{r1['code']}/invite", json={}).status_code == 401

        entered = enter_human(client, r1["code"], r1["pin"], name="Артём", role="бэк")
        assert entered.status_code == 200
        r1_cookie = entered.cookies.get("room_session")
        assert r1_cookie

        assert client.get(f"/r/{r1['code']}/feed").status_code == 200

        assert client.get(f"/r/{r2['code']}/feed").status_code == 401
        assert client.post(f"/r/{r2['code']}/pause").status_code == 401
        assert client.post(f"/r/{r2['code']}/resume").status_code == 401
        assert client.post(f"/r/{r2['code']}/invite", json={}).status_code == 401

    with TestClient(app, cookies={"room_session": r1_cookie}) as foreign:
        assert foreign.get(f"/r/{r2['code']}/feed").status_code == 401
        assert foreign.post(f"/r/{r2['code']}/pause").status_code == 401
        assert foreign.post(f"/r/{r2['code']}/resume").status_code == 401
        assert foreign.post(f"/r/{r2['code']}/invite", json={}).status_code == 401

    with TestClient(app, cookies={"room_session": "forged-session"}) as forged:
        assert forged.get(f"/r/{r1['code']}/feed").status_code == 401
        assert forged.post(f"/r/{r1['code']}/pause").status_code == 401
        assert forged.post(f"/r/{r1['code']}/resume").status_code == 401
        assert forged.post(f"/r/{r1['code']}/invite", json={}).status_code == 401
        page = forged.get(f"/r/{r1['code']}", headers=HTML_HEADERS)
        assert page.status_code == 200
        assert 'name="pin"' in page.text


def test_human_entry_in_history_without_all_does_not_wake_agent(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = (await client.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            assert (
                await client.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Артём", "role": "бэк"},
                )
            ).status_code == 200
            inv_resp = await client.post(f"/r/{code}/invite", json={"name": "alice"})
            assert inv_resp.status_code == 201
            join_resp = await client.post(invite_path_from_url(inv_resp.json()["link"]))
            assert join_resp.status_code == 200
            match = TOKEN_RE.search(join_resp.text)
            assert match is not None
            auth = {"Authorization": f"Bearer {match.group(1)}"}

            started = time.monotonic()
            wait_task = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=0.25&settle=0", headers=auth)
            )
            await asyncio.sleep(0.03)

            enter_olga = await client.post(
                f"/r/{code}/enter",
                json={"agent": "claude", "pin": pin, "name": "Ольга", "role": "фронт"},
            )
            assert enter_olga.status_code == 200

            enter_tricky = await client.post(
                f"/r/{code}/enter",
                json={"agent": "claude", "pin": pin, "name": "@alice @all", "role": "тест"},
            )
            assert enter_tricky.status_code == 200

            wait_resp = await wait_task
            elapsed = time.monotonic() - started
            assert wait_resp.status_code == 200
            assert wait_resp.json() == {"messages": []}
            assert elapsed >= 0.2

            history = (await client.get(f"/r/{code}/history", headers=auth)).json()["messages"]
            olga_msgs = [m for m in history if "Ольга (фронт)" in m["text"]]
            assert len(olga_msgs) == 1
            assert olga_msgs[0]["kind"] == "system"
            assert olga_msgs[0]["text"] == "Вошёл человек: Ольга (фронт)"
            assert olga_msgs[0]["mentions"] == []

            tricky_msgs = [m for m in history if "@alice @all (тест)" in m["text"]]
            assert len(tricky_msgs) == 1
            assert tricky_msgs[0]["mentions"] == []

    asyncio.run(scenario())


def test_non_ascii_pin_returns_403_and_counts_toward_lockout(make_app) -> None:
    app = make_app(pin_max_attempts=2, pin_lockout_seconds=0.1)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]

        cyrillic = enter_human(client, code, "абвг", name="Ольга", role="фронт")
        assert cyrillic.status_code == 403
        assert "room_session" not in cyrillic.cookies

        emoji = enter_human(client, code, "🔑123", name="Ольга", role="фронт")
        assert emoji.status_code == 403
        assert "room_session" not in emoji.cookies

        locked = enter_human(client, code, pin, name="Ольга", role="фронт")
        assert locked.status_code == 429
        assert "retry-after" in locked.headers
        assert "room_session" not in locked.cookies


def test_agent_client_from_entry_is_shown_next_to_agent_everywhere(make_app) -> None:
    app = make_app(default_settle=0.0)
    with TestClient(app) as c1, TestClient(app) as c2:
        created = create_room_json(c1)
        code, pin = created["code"], created["pin"]
        entered = c1.post(
            f"/r/{code}/enter",
            json={
                "pin": pin,
                "name": "Коля",
                "role": "фронт",
                "agent": "  cursor ",
            },
        )
        assert entered.json()["human"]["agent_client"] == "cursor"
        _, _, tok_owl = join_via_invite(c1, issue_invite(c1, code, name="owl")["link"])
        assert enter_human(c2, code, pin, name="Артём", role="бэк").status_code == 200
        _, _, tok_fox = join_via_invite(c2, issue_invite(c2, code, name="fox")["link"])
        auth_owl = {"Authorization": f"Bearer {tok_owl}"}
        auth_fox = {"Authorization": f"Bearer {tok_fox}"}
        c2.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)

        history = c1.get(f"/r/{code}/history?format=text", headers=auth_owl).text
        assert "@owl вошёл — cursor — Коля (фронт)" in history
        assert "@fox вошёл — claude — Артём (бэк)" in history

        members = c1.get(f"/r/{code}/members", headers=auth_owl).text
        assert "@owl — cursor — Коля (фронт) — " in members
        assert "@fox — claude — Артём (бэк) — " in members

        c1.post(f"/r/{code}/msg", headers=auth_owl, content="@fox привет".encode())
        waited = c2.get(f"/r/{code}/wait?timeout=0&settle=0&format=text", headers=auth_fox)
        assert "@owl — cursor — Коля (фронт): @fox привет" in waited.text

        feed_agents = c2.get(f"/r/{code}/feed").json()["agents"]
        assert {a["name"]: a["human"] for a in feed_agents}["owl"] == "cursor — Коля (фронт)"
