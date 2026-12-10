import asyncio
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_room import Settings
from agent_room.__main__ import main as run_main
from tests.conftest import (
    TOKEN_RE,
    create_room_json,
    enter_human,
    invite_path_from_url,
    join_via_invite,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "agent_room" / "static"


async def _enter_and_join(
    client: httpx.AsyncClient,
    code: str,
    pin: str,
    human_name: str,
    human_role: str,
    agent_name: str = "",
) -> tuple[str, str]:
    enter_resp = await client.post(
        f"/r/{code}/enter",
        json={"pin": pin, "name": human_name, "role": human_role},
    )
    assert enter_resp.status_code == 200
    payload = {"name": agent_name} if agent_name else {}
    inv_resp = await client.post(f"/r/{code}/invite", json=payload)
    assert inv_resp.status_code == 201
    inv_link = inv_resp.json()["link"]
    join_resp = await client.post(invite_path_from_url(inv_link))
    assert join_resp.status_code == 200
    match = TOKEN_RE.search(join_resp.text)
    assert match is not None
    return match.group(1), inv_link


def _assert_one_line_410(resp: httpx.Response, expected_reason_part: str) -> None:
    assert resp.status_code == 410
    assert resp.headers["content-type"].startswith("text/plain")
    lines = resp.text.strip().splitlines()
    assert len(lines) == 1
    assert expected_reason_part.lower() in lines[0].lower()


def test_human_exit_button_removes_human_and_agent_with_all_and_410(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as anon,
        ):
            created = (await c1.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            tok_fox, _ = await _enter_and_join(c1, code, pin, "Артём", "бэк", "fox")
            tok_owl, inv_owl_link = await _enter_and_join(c2, code, pin, "Ольга", "фронт", "owl")
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Unauthenticated and unknown room exit checks
            assert (await anon.post(f"/r/{code}/exit")).status_code == 401
            assert (await c2.post("/r/no-such-room/exit")).status_code == 404

            # Advance cursors past join announcements
            assert (
                await c1.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            ).status_code == 200
            assert (
                await c2.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_owl)
            ).status_code == 200

            started = time.monotonic()
            fox_wait = asyncio.create_task(
                c1.get(f"/r/{code}/wait?timeout=5&settle=0", headers=auth_fox)
            )
            owl_wait = asyncio.create_task(
                c2.get(f"/r/{code}/wait?timeout=5&settle=0", headers=auth_owl)
            )
            await asyncio.sleep(0.03)

            exit_resp = await c2.post(f"/r/{code}/exit")
            assert exit_resp.status_code == 200

            fox_wait_resp = await fox_wait
            owl_wait_resp = await owl_wait
            assert time.monotonic() - started < 1.5

            _assert_one_line_410(owl_wait_resp, "твой человек вышел")
            reason_line = owl_wait_resp.text

            assert fox_wait_resp.status_code == 200
            msgs = fox_wait_resp.json()["messages"]
            assert len(msgs) == 1
            assert msgs[0]["kind"] == "system"
            assert msgs[0]["text"] == "@owl вышел: Ольга (фронт) покинул комнату"
            assert msgs[0]["mentions"] == ["all"]

            # Next commands with @owl token return 410 with the same reason while room is open
            inv_owl_path = invite_path_from_url(inv_owl_link)
            for method, path in (
                ("GET", f"/r/{code}/wait?timeout=0&settle=0"),
                ("POST", f"/r/{code}/msg"),
                ("GET", f"/r/{code}/me"),
                ("GET", f"/r/{code}/members"),
                ("GET", f"/r/{code}/history"),
                ("GET", f"/r/{code}/rules"),
                ("POST", f"/r/{code}/leave"),
                ("POST", inv_owl_path),
            ):
                resp = await c2.request(method, path, headers=auth_owl, content=b"ping")
                assert resp.status_code == 410
                assert resp.text == reason_line

            # Olga and @owl are gone from /members and /feed
            members = await c1.get(f"/r/{code}/members", headers=auth_fox)
            assert members.status_code == 200
            assert members.text == "@fox — Артём (бэк) — занят\n"

            feed = (await c1.get(f"/r/{code}/feed")).json()
            assert [h["label"] for h in feed["humans"]] == ["Артём (бэк)"]
            assert [a["name"] for a in feed["agents"]] == ["fox"]

            # Departed agent name @owl stays reserved in the room
            assert (await c1.post(f"/r/{code}/agents/fox/disconnect")).status_code == 200
            assert (await c1.post(f"/r/{code}/invite", json={"name": "owl"})).status_code == 409

    asyncio.run(scenario())


def test_human_exit_without_agent_announces_without_all_and_does_not_wake_agent(
    make_app,
) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c3,
        ):
            created = (await c1.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            tok_fox, _ = await _enter_and_join(c1, code, pin, "Артём", "бэк", "fox")
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            assert (
                await c2.post(f"/r/{code}/enter", json={"pin": pin, "name": "Ольга", "role": ""})
            ).status_code == 200
            assert (
                await c3.post(
                    f"/r/{code}/enter",
                    json={"pin": pin, "name": "@fox @all", "role": "тест"},
                )
            ).status_code == 200

            started = time.monotonic()
            fox_wait = asyncio.create_task(
                c1.get(f"/r/{code}/wait?timeout=0.25&settle=0", headers=auth_fox)
            )
            await asyncio.sleep(0.03)

            assert (await c2.post(f"/r/{code}/exit")).status_code == 200
            assert (await c3.post(f"/r/{code}/exit")).status_code == 200

            wait_resp = await fox_wait
            elapsed = time.monotonic() - started
            assert wait_resp.status_code == 200
            assert wait_resp.json() == {"messages": []}
            assert elapsed >= 0.2

            history = (await c1.get(f"/r/{code}/history", headers=auth_fox)).json()["messages"]
            olga_exit = [m for m in history if m["text"] == "Ольга вышел"]
            assert len(olga_exit) == 1
            assert olga_exit[0]["kind"] == "system"
            assert olga_exit[0]["mentions"] == []

            tricky_exit = [m for m in history if m["text"] == "@fox @all (тест) вышел"]
            assert len(tricky_exit) == 1
            assert tricky_exit[0]["mentions"] == []

            feed = (await c1.get(f"/r/{code}/feed")).json()
            assert [h["label"] for h in feed["humans"]] == ["Артём (бэк)"]

    asyncio.run(scenario())


def test_human_session_invalidated_after_exit_and_closes_own_sockets(make_app) -> None:
    app = make_app()
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]

        artem_resp = enter_human(client, code, pin, name="Артём", role="бэк")
        assert artem_resp.status_code == 200
        artem_session = artem_resp.cookies.get("room_session")
        assert artem_session
        client.cookies.clear()

        olga_resp = enter_human(client, code, pin, name="Ольга", role="фронт")
        assert olga_resp.status_code == 200
        olga_session = olga_resp.cookies.get("room_session")
        assert olga_session
        client.cookies.clear()

        artem_hdr = {"cookie": f"room_session={artem_session}"}
        olga_hdr = {"cookie": f"room_session={olga_session}"}

        with (
            client.websocket_connect(f"/r/{code}/ws", headers=artem_hdr) as ws_artem,
            client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as ws_olga,
        ):
            assert ws_artem.receive_json()["type"] == "snapshot"
            assert ws_olga.receive_json()["type"] == "snapshot"

            exit_resp = client.post(f"/r/{code}/exit", headers=olga_hdr)
            assert exit_resp.status_code == 200

            # Olga's open page socket closes with unauthorized code
            with pytest.raises(WebSocketDisconnect) as exc_olga:
                ws_olga.receive_json()
            assert exc_olga.value.code == 4401

            # Artem receives members update + system message
            evs = {ev["type"]: ev for ev in (ws_artem.receive_json(), ws_artem.receive_json())}
            assert set(evs) == {"members", "message"}
            assert [h["label"] for h in evs["members"]["humans"]] == ["Артём (бэк)"]
            assert evs["message"]["message"]["text"] == "Ольга (фронт) вышел"

        # Old session cookie is no longer valid anywhere; page requires PIN again
        page = client.get(f"/r/{code}", headers=olga_hdr)
        assert page.status_code == 200
        assert 'name="pin"' in page.text
        assert "/static/entry.js" in page.text
        assert "/static/view.js" not in page.text

        assert client.get(f"/r/{code}/feed", headers=olga_hdr).status_code == 401
        assert client.post(f"/r/{code}/pause", headers=olga_hdr).status_code == 401
        assert client.post(f"/r/{code}/resume", headers=olga_hdr).status_code == 401
        assert client.post(f"/r/{code}/invite", json={}, headers=olga_hdr).status_code == 401
        assert client.post(f"/r/{code}/exit", headers=olga_hdr).status_code == 401

        with (
            client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as ws_retry,
            pytest.raises(WebSocketDisconnect) as exc_retry,
        ):
            ws_retry.receive_json()
        assert exc_retry.value.code == 4401

        # Re-entering with PIN creates a fresh valid session
        reenter = enter_human(client, code, pin, name="Ольга", role="фронт")
        assert reenter.status_code == 200
        new_session = reenter.cookies.get("room_session")
        assert new_session and new_session != olga_session
        reentered_page = client.get(f"/r/{code}", headers={"cookie": f"room_session={new_session}"})
        assert reentered_page.status_code == 200
        assert "/static/view.js" in reentered_page.text


def test_socket_closed_beyond_timeout_triggers_leave_while_reconnect_cancels_it(make_app) -> None:
    app = make_app(human_leave_timeout=0.18)
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]

        artem_resp = enter_human(client, code, pin, name="Артём", role="бэк")
        assert artem_resp.status_code == 200
        artem_session = artem_resp.cookies.get("room_session")
        assert artem_session
        inv_fox = client.post(
            f"/r/{code}/invite",
            json={"name": "fox"},
            headers={"cookie": f"room_session={artem_session}"},
        )
        assert inv_fox.status_code == 201
        _, _, tok_fox = join_via_invite(client, inv_fox.json()["link"])
        assert tok_fox is not None
        client.cookies.clear()

        olga_resp = enter_human(client, code, pin, name="Ольга", role="фронт")
        assert olga_resp.status_code == 200
        olga_session = olga_resp.cookies.get("room_session")
        assert olga_session
        inv_owl = client.post(
            f"/r/{code}/invite",
            json={"name": "owl"},
            headers={"cookie": f"room_session={olga_session}"},
        )
        assert inv_owl.status_code == 201
        _, _, tok_owl = join_via_invite(client, inv_owl.json()["link"])
        assert tok_owl is not None
        client.cookies.clear()

        artem_hdr = {"cookie": f"room_session={artem_session}"}
        olga_hdr = {"cookie": f"room_session={olga_session}"}
        auth_fox = {"Authorization": f"Bearer {tok_fox}"}
        auth_owl = {"Authorization": f"Bearer {tok_owl}"}

        # Flush join messages for @fox
        assert client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox).status_code == 200

        # 1) Olga connects, disconnects, and reconnects before threshold -> nothing changes
        with client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as ws1:
            assert ws1.receive_json()["type"] == "snapshot"
        time.sleep(0.07)
        with client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as ws2:
            assert ws2.receive_json()["type"] == "snapshot"
            time.sleep(0.22)
            # Still present past original disconnect + threshold
            assert client.get(f"/r/{code}/feed", headers=olga_hdr).status_code == 200
            assert client.get(f"/r/{code}/me", headers=auth_owl).status_code == 200
            assert client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox).json() == {
                "messages": []
            }

        # 2) After ws2 closes without reconnect past threshold -> Olga & @owl leave
        time.sleep(0.26)

        assert client.get(f"/r/{code}/feed", headers=olga_hdr).status_code == 401
        owl_me = client.get(f"/r/{code}/me", headers=auth_owl)
        assert owl_me.status_code == 410
        assert "твой человек вышел" in owl_me.text.lower()

        fox_msgs = client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox).json()[
            "messages"
        ]
        assert len(fox_msgs) == 1
        assert fox_msgs[0]["text"] == "@owl вышел: Ольга (фронт) покинул комнату"
        assert fox_msgs[0]["mentions"] == ["all"]

        artem_feed = client.get(f"/r/{code}/feed", headers=artem_hdr).json()
        assert [h["label"] for h in artem_feed["humans"]] == ["Артём (бэк)"]
        assert [a["name"] for a in artem_feed["agents"]] == ["fox"]


def test_human_stays_while_at_least_one_tab_is_open(make_app) -> None:
    app = make_app(human_leave_timeout=0.14)
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]

        olga_resp = enter_human(client, code, pin, name="Ольга", role="фронт")
        assert olga_resp.status_code == 200
        olga_session = olga_resp.cookies.get("room_session")
        assert olga_session
        olga_hdr = {"cookie": f"room_session={olga_session}"}

        inv_owl = client.post(f"/r/{code}/invite", json={"name": "owl"}, headers=olga_hdr)
        assert inv_owl.status_code == 201
        _, _, tok_owl = join_via_invite(client, inv_owl.json()["link"])
        assert tok_owl is not None
        auth_owl = {"Authorization": f"Bearer {tok_owl}"}
        client.cookies.clear()

        with client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as tab1:
            assert tab1.receive_json()["type"] == "snapshot"
            with client.websocket_connect(f"/r/{code}/ws", headers=olga_hdr) as tab2:
                assert tab2.receive_json()["type"] == "snapshot"
            # tab2 closed, tab1 remains open longer than threshold
            time.sleep(0.22)
            assert client.get(f"/r/{code}/feed", headers=olga_hdr).status_code == 200
            assert client.get(f"/r/{code}/me", headers=auth_owl).status_code == 200
            assert client.post(f"/r/{code}/pause", headers=olga_hdr).status_code == 200
            evs = {ev["type"]: ev for ev in (tab1.receive_json(), tab1.receive_json())}
            assert evs["pause"] == {"type": "pause", "paused": True}

        # Once the last tab closes and threshold passes, Olga leaves and room closes
        time.sleep(0.22)
        assert client.get(f"/r/{code}").status_code == 404
        assert client.get(f"/r/{code}/me", headers=auth_owl).status_code == 404


def test_last_human_exit_deletes_room_and_returns_not_found_everywhere(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = (await client.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            tok_owl, inv_link = await _enter_and_join(client, code, pin, "Ольга", "фронт", "owl")
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}
            inv_path = invite_path_from_url(inv_link)

            started = time.monotonic()
            owl_wait = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=5&settle=0", headers=auth_owl)
            )
            await asyncio.sleep(0.03)

            exit_resp = await client.post(f"/r/{code}/exit")
            assert exit_resp.status_code == 200

            # Active listener of the departing human's agent still receives 410 reason
            owl_wait_resp = await owl_wait
            assert time.monotonic() - started < 1.5
            _assert_one_line_410(owl_wait_resp, "твой человек вышел")

            # Room is deleted: all agent endpoints return 404 "Комнаты нет." one line
            for method, path in (
                ("GET", f"/r/{code}/wait?timeout=0&settle=0"),
                ("POST", f"/r/{code}/msg"),
                ("GET", f"/r/{code}/me"),
                ("GET", f"/r/{code}/members"),
                ("GET", f"/r/{code}/history"),
                ("GET", f"/r/{code}/history?format=text"),
                ("GET", f"/r/{code}/rules"),
                ("POST", f"/r/{code}/leave"),
                ("GET", inv_path),
                ("POST", inv_path),
            ):
                resp = await client.request(method, path, headers=auth_owl, content=b"hi")
                assert resp.status_code == 404, f"{method} {path} returned {resp.status_code}"
                assert resp.headers["content-type"].startswith("text/plain")
                assert resp.text == "Комнаты нет.\n"

            # Page shows "Комнаты нет" with "Создать новую" button
            page = await client.get(f"/r/{code}")
            assert page.status_code == 404
            assert "text/html" in page.headers["content-type"]
            assert "Комнаты нет" in page.text
            assert "Создать новую" in page.text
            assert 'href="/"' in page.text

            # Page API endpoints also return 404
            for method, path in (
                ("POST", f"/r/{code}/enter"),
                ("GET", f"/r/{code}/feed"),
                ("POST", f"/r/{code}/pause"),
                ("POST", f"/r/{code}/resume"),
                ("POST", f"/r/{code}/invite"),
                ("POST", f"/r/{code}/exit"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 404

    asyncio.run(scenario())

    # Also verify page WebSocket closes with 4404 when last human exits
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        pin = created["pin"]
        enter_resp = enter_human(client, code, pin, name="Ольга", role="")
        assert enter_resp.status_code == 200
        session = enter_resp.cookies.get("room_session")
        assert session
        hdr = {"cookie": f"room_session={session}"}
        client.cookies.clear()

        with client.websocket_connect(f"/r/{code}/ws", headers=hdr) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            assert client.post(f"/r/{code}/exit", headers=hdr).status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_closed:
                ws.receive_json()
            assert exc_closed.value.code == 4404

        assert client.get(f"/r/{code}").status_code == 404


def test_settings_and_launch_configure_leave_timeout_and_ws_ping(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = Settings()
    assert settings.human_leave_timeout == 20.0
    assert settings.ws_ping_interval == 5.0
    assert settings.ws_ping_timeout == 5.0

    captured: dict[str, object] = {}

    def fake_uvicorn_run(app: object, **kwargs: object) -> None:
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr("agent_room.__main__.uvicorn.run", fake_uvicorn_run)
    run_main(["--data", str(tmp_path / "room-data")])
    assert captured["workers"] == 1
    assert captured["ws_ping_interval"] == 5.0
    assert captured["ws_ping_timeout"] == 5.0


def test_view_page_has_exit_button_wired_to_exit_endpoint() -> None:
    html = (STATIC_DIR / "view.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "view.js").read_text(encoding="utf-8")
    assert "Выйти" in html
    assert "/exit" in js
