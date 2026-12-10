import asyncio
import concurrent.futures
import re
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import (
    create_room_json,
    enter_human,
    invite_and_join_agent,
    issue_invite,
    join_via_invite,
)


def _flush_wait(client: TestClient, code: str, token: str) -> None:
    resp = client.get(
        f"/r/{code}/wait?timeout=0&settle=0",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200


def _assert_ws_closes(
    client: TestClient,
    path: str,
    *,
    expected_code: int,
    reason_part: str,
) -> tuple[int, str]:
    with (
        client.websocket_connect(path) as ws,
        pytest.raises(WebSocketDisconnect) as exc_info,
    ):
        ws.receive_text()
    code = exc_info.value.code
    reason = exc_info.value.reason or ""
    assert code == expected_code
    assert 4000 <= code <= 4999
    assert reason_part.lower() in reason.lower()
    return code, reason


def test_agent_ws_auth_rejects_missing_invalid_unknown_room_and_revoked_tokens(
    make_app,
) -> None:
    app = make_app()
    with TestClient(app) as h1, TestClient(app) as h2:
        room1 = create_room_json(h1)
        room2 = create_room_json(h1)
        c1, p1 = room1["code"], room1["pin"]
        c2, p2 = room2["code"], room2["pin"]

        assert enter_human(h1, c1, p1, name="Артём", role="бэк").status_code == 200
        assert enter_human(h2, c1, p1, name="Ольга", role="фронт").status_code == 200
        inv_fox = issue_invite(h1, c1, name="fox")
        _, _, tok_fox = join_via_invite(h1, inv_fox["link"])
        inv_owl = issue_invite(h2, c1, name="owl")
        _, _, tok_owl = join_via_invite(h2, inv_owl["link"])
        assert tok_fox is not None
        assert tok_owl is not None

        _, _, tok_other = invite_and_join_agent(h1, c2, p2, name="wolf")
        assert tok_other is not None

        # Unknown room -> 4404
        _assert_ws_closes(
            h1,
            f"/r/no-such-room/agent/ws?token={tok_fox}",
            expected_code=4404,
            reason_part="комнаты нет",
        )

        # Missing token, wrong token, token from another room -> 4401
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws",
            expected_code=4401,
            reason_part="токен",
        )
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token=wrong-token",
            expected_code=4401,
            reason_part="токен",
        )
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token={tok_other}",
            expected_code=4401,
            reason_part="токен",
        )

        # Invalid settle query parameter -> 4400
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token={tok_fox}&settle=abc",
            expected_code=4400,
            reason_part="settle",
        )

        # Revoked after agent leave -> 4410
        assert (
            h1.post(f"/r/{c1}/leave", headers={"Authorization": f"Bearer {tok_fox}"}).status_code
            == 200
        )
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token={tok_fox}",
            expected_code=4410,
            reason_part="ты вышел",
        )

        # Revoked after human disconnects agent -> 4411
        inv_lynx = issue_invite(h1, c1, name="lynx")
        _, _, tok_lynx = join_via_invite(h1, inv_lynx["link"])
        assert tok_lynx is not None
        assert h2.post(f"/r/{c1}/agents/lynx/disconnect").status_code == 200
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token={tok_lynx}",
            expected_code=4411,
            reason_part="тебя отключил человек: ольга (фронт)",
        )

        # Revoked after human leaves -> 4412
        assert h2.post(f"/r/{c1}/exit").status_code == 200
        _assert_ws_closes(
            h1,
            f"/r/{c1}/agent/ws?token={tok_owl}",
            expected_code=4412,
            reason_part="твой человек вышел",
        )


def test_agent_ws_delivers_addressed_batch_after_settle_in_history_format(make_app) -> None:
    app = make_app(default_settle=0.1, settle_cap_multiplier=2.0)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok_a = invite_and_join_agent(
            client, code, pin, name="alice", human_name="Артём", human_role="бэк"
        )
        _, _, tok_b = invite_and_join_agent(
            client, code, pin, name="bob", human_name="Ольга", human_role="фронт"
        )
        _, _, tok_c = invite_and_join_agent(
            client, code, pin, name="charlie", human_name="Иван", human_role="тест"
        )
        assert tok_a is not None
        assert tok_b is not None
        assert tok_c is not None
        auth_a = {"Authorization": f"Bearer {tok_a}"}
        auth_b = {"Authorization": f"Bearer {tok_b}"}
        auth_c = {"Authorization": f"Bearer {tok_c}"}

        for tok in (tok_a, tok_b, tok_c):
            _flush_wait(client, code, tok)

        # Bob posts an unaddressed message first so Charlie can reply to it
        bob_post = client.post(
            f"/r/{code}/msg",
            headers=auth_b,
            content="моё исходное сообщение".encode(),
        )
        assert bob_post.status_code == 200
        bob_msg_id = int(bob_post.text.splitlines()[0].split("#")[1])

        with client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}&settle=0.1") as ws_bob:
            # 1) Direct @BOB (case-insensitive)
            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_a, content="@BOB вопрос 1".encode()
                ).status_code
                == 200
            )
            # 2) Unaddressed to bob (must be excluded)
            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_a, content="@charlie чужое".encode()
                ).status_code
                == 200
            )
            # 3) @all from alice (must be included)
            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_a, content="@all общий апдейт".encode()
                ).status_code
                == 200
            )
            # 4) Bob's own message mentioning @bob and @all (must NOT be self-delivered)
            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_b, content="@bob @all от себя".encode()
                ).status_code
                == 200
            )
            # 5) Reply to bob's message without @bob mention (must be included)
            assert (
                client.post(
                    f"/r/{code}/msg?reply_to={bob_msg_id}",
                    headers=auth_c,
                    content="подтверждаю".encode(),
                ).status_code
                == 200
            )

            frame1 = ws_bob.receive_text()
            lines = frame1.splitlines()
            assert len(lines) == 3
            assert re.match(
                r"^#\d+ \d\d:\d\d:\d\d @alice — claude — Артём \(бэк\): @BOB вопрос 1$",
                lines[0],
            )
            assert re.match(
                r"^#\d+ \d\d:\d\d:\d\d @alice — claude — Артём \(бэк\): @all общий апдейт$",
                lines[1],
            )
            assert re.match(
                rf"^#\d+ \d\d:\d\d:\d\d @charlie — claude — Иван \(тест\) "
                rf"\(ответ на #{bob_msg_id} @bob: «моё исходное сообщение»\): подтверждаю$",
                lines[2],
            )
            assert "чужое" not in frame1
            assert "от себя" not in frame1

            # Next quiet burst arrives as a second single frame after settle
            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_a, content="@bob вторая пачка".encode()
                ).status_code
                == 200
            )
            frame2 = ws_bob.receive_text()
            assert len(frame2.splitlines()) == 1
            assert "@bob вторая пачка" in frame2


def test_agent_ws_delivers_preexisting_messages_first_and_advances_cursor_only_after_send(
    make_app,
) -> None:
    app = make_app(default_settle=0.04)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok_a = invite_and_join_agent(
            client, code, pin, name="alice", human_name="Артём", human_role="бэк"
        )
        _, _, tok_b = invite_and_join_agent(
            client, code, pin, name="bob", human_name="Ольга", human_role="фронт"
        )
        assert tok_a is not None
        assert tok_b is not None
        auth_a = {"Authorization": f"Bearer {tok_a}"}
        auth_b = {"Authorization": f"Bearer {tok_b}"}
        _flush_wait(client, code, tok_b)

        # Messages arrive while @bob is not connected
        assert (
            client.post(
                f"/r/{code}/msg", headers=auth_a, content="@bob до сокета 1".encode()
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/r/{code}/msg", headers=auth_a, content="@bob до сокета 2".encode()
            ).status_code
            == 200
        )

        # First frame delivers both preexisting messages
        with client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}") as ws_bob:
            first_frame = ws_bob.receive_text()
            lines = first_frame.splitlines()
            assert len(lines) == 2
            assert "@bob до сокета 1" in lines[0]
            assert "@bob до сокета 2" in lines[1]

        # Cursor shifted after successful send -> no duplicates on next wait
        after_ok = client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_b).json()
        assert after_ok == {"messages": []}

        # Send a new message, then fail ASGI send_text -> cursor must NOT advance
        assert (
            client.post(
                f"/r/{code}/msg",
                headers=auth_a,
                content="@bob не терять при обрыве send".encode(),
            ).status_code
            == 200
        )

        async def fail_on_text_send() -> None:
            connected = False
            disconnected = asyncio.Event()

            async def receive() -> dict[str, object]:
                nonlocal connected
                if not connected:
                    connected = True
                    return {"type": "websocket.connect"}
                await disconnected.wait()
                return {"type": "websocket.disconnect", "code": 1006}

            async def send(message: dict[str, object]) -> None:
                if message.get("type") == "websocket.send":
                    disconnected.set()
                    raise WebSocketDisconnect(code=1006)

            scope = {
                "type": "websocket",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "scheme": "ws",
                "path": f"/r/{code}/agent/ws",
                "raw_path": f"/r/{code}/agent/ws".encode(),
                "query_string": f"token={tok_b}&settle=0".encode(),
                "headers": [(b"host", b"testserver")],
                "subprotocols": [],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "root_path": "",
            }
            await asyncio.wait_for(app(scope, receive, send), timeout=2.0)

        asyncio.run(fail_on_text_send())

        # Unread message must still be preserved because send_text failed
        preserved = client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_b).json()
        assert [m["text"] for m in preserved["messages"]] == ["@bob не терять при обрыве send"]


def test_agent_ws_and_wait_supersede_each_other_bidirectionally(make_app) -> None:
    app = make_app(default_settle=0.02)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok_a = invite_and_join_agent(
            client, code, pin, name="alice", human_name="Артём", human_role="бэк"
        )
        _, _, tok_b = invite_and_join_agent(
            client, code, pin, name="bob", human_name="Ольга", human_role="фронт"
        )
        assert tok_a is not None
        assert tok_b is not None
        auth_a = {"Authorization": f"Bearer {tok_a}"}
        auth_b = {"Authorization": f"Bearer {tok_b}"}
        _flush_wait(client, code, tok_b)

        # 1) New WebSocket supersedes existing WebSocket
        with (
            client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}&settle=0") as ws1,
            client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}&settle=0") as ws2,
        ):
            with pytest.raises(WebSocketDisconnect) as exc_ws1:
                ws1.receive_text()
            assert exc_ws1.value.code == 4409
            assert "другой слушатель" in (exc_ws1.value.reason or "").lower()

            # Bob stays listening via ws2 and receives messages
            me = client.get(f"/r/{code}/me", headers=auth_b)
            assert "Статус: слушает\n" in me.text

            assert (
                client.post(
                    f"/r/{code}/msg", headers=auth_a, content="@bob для ws2".encode()
                ).status_code
                == 200
            )
            assert "@bob для ws2" in ws2.receive_text()

            # 2) HTTP /wait supersedes active WebSocket
            wait_resp = client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_b)
            assert wait_resp.status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_ws2:
                ws2.receive_text()
            assert exc_ws2.value.code == 4409
            assert "другой слушатель" in (exc_ws2.value.reason or "").lower()

        # 3) WebSocket supersedes active HTTP /wait (409)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            started = time.monotonic()
            wait_future = pool.submit(
                client.get,
                f"/r/{code}/wait?timeout=5&settle=0",
                headers=auth_b,
            )
            time.sleep(0.05)

            with client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}&settle=0") as ws3:
                superseded_wait = wait_future.result(timeout=2.0)
                assert time.monotonic() - started < 1.5
                assert superseded_wait.status_code == 409
                assert "другой слушатель" in superseded_wait.text.lower()

                assert (
                    client.post(
                        f"/r/{code}/msg", headers=auth_a, content="@bob для ws3".encode()
                    ).status_code
                    == 200
                )
                assert "@bob для ws3" in ws3.receive_text()


def test_agent_ws_closes_with_distinct_4xxx_codes_on_leave_disconnect_human_exit_and_room_close(
    make_app,
) -> None:
    app = make_app(default_settle=0.02)
    with TestClient(app) as h1, TestClient(app) as h2:
        created = create_room_json(h1)
        code, pin = created["code"], created["pin"]
        assert enter_human(h1, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(h2, code, pin, name="Ольга", role="фронт").status_code == 200

        inv_fox = issue_invite(h1, code, name="fox")
        _, _, tok_fox = join_via_invite(h1, inv_fox["link"])
        inv_owl = issue_invite(h2, code, name="owl")
        _, _, tok_owl = join_via_invite(h2, inv_owl["link"])
        assert tok_fox is not None
        assert tok_owl is not None

        # 1) Agent leaves via POST /leave -> 4410
        _flush_wait(h1, code, tok_fox)
        with h1.websocket_connect(f"/r/{code}/agent/ws?token={tok_fox}&settle=0") as ws_fox:
            assert (
                h1.post(
                    f"/r/{code}/leave", headers={"Authorization": f"Bearer {tok_fox}"}
                ).status_code
                == 200
            )
            with pytest.raises(WebSocketDisconnect) as exc_leave:
                ws_fox.receive_text()
        assert exc_leave.value.code == 4410
        assert "ты вышел" in (exc_leave.value.reason or "").lower()

        # 2) Human disconnects agent -> 4411 (even during an active settle window)
        inv_lynx = issue_invite(h1, code, name="lynx")
        _, _, tok_lynx = join_via_invite(h1, inv_lynx["link"])
        assert tok_lynx is not None
        with h1.websocket_connect(f"/r/{code}/agent/ws?token={tok_lynx}&settle=0.4") as ws_lynx:
            assert (
                h2.post(
                    f"/r/{code}/msg",
                    headers={"Authorization": f"Bearer {tok_owl}"},
                    content="@lynx сообщение в окне settle".encode(),
                ).status_code
                == 200
            )
            time.sleep(0.03)
            started = time.monotonic()
            assert h2.post(f"/r/{code}/agents/lynx/disconnect").status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_disc:
                ws_lynx.receive_text()
            assert time.monotonic() - started < 0.3
        assert exc_disc.value.code == 4411
        assert "тебя отключил человек: ольга (фронт)" in (exc_disc.value.reason or "").lower()

        # 3) Human exits (room remains open with Artem) -> 4412
        _flush_wait(h2, code, tok_owl)
        with h2.websocket_connect(f"/r/{code}/agent/ws?token={tok_owl}&settle=0") as ws_owl:
            assert h2.post(f"/r/{code}/exit").status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_human:
                ws_owl.receive_text()
        assert exc_human.value.code == 4412
        assert "твой человек вышел" in (exc_human.value.reason or "").lower()

        # 4) Last human exits, closing room -> active WS gets 4412, reconnect gets 4404
        inv_bear = issue_invite(h1, code, name="bear")
        _, _, tok_bear = join_via_invite(h1, inv_bear["link"])
        assert tok_bear is not None
        with h1.websocket_connect(f"/r/{code}/agent/ws?token={tok_bear}&settle=0") as ws_bear:
            assert h1.post(f"/r/{code}/exit").status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_last_human:
                ws_bear.receive_text()
        assert exc_last_human.value.code == 4412
        assert "твой человек вышел" in (exc_last_human.value.reason or "").lower()

        # Room is now gone -> 4404
        code_closed, _ = _assert_ws_closes(
            h1,
            f"/r/{code}/agent/ws?token={tok_bear}",
            expected_code=4404,
            reason_part="комнаты нет",
        )

        # All termination codes are in 4000-4999 and distinct
        codes = {
            exc_leave.value.code,
            exc_disc.value.code,
            exc_human.value.code,
            code_closed,
            4409,
        }
        assert len(codes) == 5
        assert all(4000 <= c <= 4999 for c in codes)


def test_agent_ws_keeps_status_listening_while_open_and_busy_after_close(make_app) -> None:
    app = make_app(default_settle=0.02)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        enter_resp = enter_human(client, code, pin, name="Артём", role="бэк")
        assert enter_resp.status_code == 200
        artem_session = enter_resp.cookies.get("room_session")
        assert artem_session
        inv_a = issue_invite(client, code, name="alice")
        _, _, tok_a = join_via_invite(client, inv_a["link"])
        _, _, tok_b = invite_and_join_agent(
            client, code, pin, name="bob", human_name="Ольга", human_role="фронт"
        )
        assert tok_a is not None
        assert tok_b is not None
        auth_a = {"Authorization": f"Bearer {tok_a}"}
        auth_b = {"Authorization": f"Bearer {tok_b}"}
        _flush_wait(client, code, tok_b)
        client.cookies.clear()

        # Before WS opens -> busy
        me_before = client.get(f"/r/{code}/me", headers=auth_b)
        assert "Статус: занят\n" in me_before.text
        assert "Слушатель сейчас: НЕ АКТИВЕН\n" in me_before.text

        with client.websocket_connect(
            f"/r/{code}/ws",
            headers={"cookie": f"room_session={artem_session}"},
        ) as page_ws:
            assert page_ws.receive_json()["type"] == "snapshot"

            with client.websocket_connect(f"/r/{code}/agent/ws?token={tok_b}&settle=0") as agent_ws:
                # Page WS notified of status -> слушает
                ev_on = page_ws.receive_json()
                assert ev_on == {
                    "type": "agent_status",
                    "agent": "bob",
                    "listening": True,
                    "status": "слушает",
                }

                me_while = client.get(f"/r/{code}/me", headers=auth_b)
                assert "Статус: слушает\n" in me_while.text
                assert "Слушатель сейчас: активен\n" in me_while.text

                members_while = client.get(f"/r/{code}/members", headers=auth_a)
                assert "@bob — claude — Ольга (фронт) — слушает\n" in members_while.text

                # Sending to @bob while WS open must NOT warn "сейчас занят"
                send_resp = client.post(
                    f"/r/{code}/msg",
                    headers=auth_a,
                    content="@bob на связи?".encode(),
                )
                assert send_resp.status_code == 200
                assert "занят" not in send_resp.text

                # Consume page message event & agent frame
                assert page_ws.receive_json()["type"] == "message"
                assert "@bob на связи?" in agent_ws.receive_text()

            # After WS closes -> page WS gets занят, /me and /members show занят
            ev_off = page_ws.receive_json()
            assert ev_off == {
                "type": "agent_status",
                "agent": "bob",
                "listening": False,
                "status": "занят",
            }

            me_after = client.get(f"/r/{code}/me", headers=auth_b)
            assert "Статус: занят\n" in me_after.text
            assert "Слушатель сейчас: НЕ АКТИВЕН\n" in me_after.text

            members_after = client.get(f"/r/{code}/members", headers=auth_a)
            assert "@bob — claude — Ольга (фронт) — занят\n" in members_after.text


def test_rules_include_claude_code_monitor_ws_with_timeout_and_curl_fallback(make_app) -> None:
    app_http = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app_http) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok = invite_and_join_agent(client, code, pin, name="fox")
        assert tok is not None

        rules = client.get(f"/r/{code}/rules/listener", headers={"Authorization": f"Bearer {tok}"})
        assert rules.status_code == 200
        text = rules.text

        assert "Monitor" in text
        assert "Claude Code" in text
        assert "`ws`" in text
        assert "timeout_ms=1800000" in text
        assert f"ws://10.0.0.5:8787/r/{code}/agent/ws?token={tok}" in text
        assert (
            f'while curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"http://10.0.0.5:8787/r/{code}/wait?timeout=300&format=text"; '
            'do :; done; echo "СЛУШАТЕЛЬ ОСТАНОВЛЕН"'
        ) in text
        assert "{{" not in text
        assert "}}" not in text

    app_https = make_app(public_url="https://room.example.com")
    with TestClient(app_https) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok = invite_and_join_agent(client, code, pin, name="fox")
        assert tok is not None

        rules = client.get(f"/r/{code}/rules/listener", headers={"Authorization": f"Bearer {tok}"})
        assert rules.status_code == 200
        assert f"wss://room.example.com/r/{code}/agent/ws?token={tok}" in rules.text


def test_agent_ws_superseded_during_inflight_send_does_not_regress_cursor(make_app) -> None:
    app = make_app(default_settle=0.0)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok_a = invite_and_join_agent(
            client, code, pin, name="alice", human_name="Артём", human_role="бэк"
        )
        _, _, tok_b = invite_and_join_agent(
            client, code, pin, name="bob", human_name="Ольга", human_role="фронт"
        )
        assert tok_a is not None
        assert tok_b is not None
        auth_a = {"Authorization": f"Bearer {tok_a}"}
        auth_b = {"Authorization": f"Bearer {tok_b}"}
        _flush_wait(client, code, tok_b)

        assert (
            client.post(
                f"/r/{code}/msg", headers=auth_a, content="@bob сообщение 1".encode()
            ).status_code
            == 200
        )

        async def scenario() -> None:
            send_started = asyncio.Event()
            release_send = asyncio.Event()
            closed_event = asyncio.Event()
            close_codes: list[int] = []
            connected = False

            async def receive() -> dict[str, object]:
                nonlocal connected
                if not connected:
                    connected = True
                    return {"type": "websocket.connect"}
                await closed_event.wait()
                return {"type": "websocket.disconnect", "code": 1000}

            async def send(message: dict[str, object]) -> None:
                if message.get("type") == "websocket.send":
                    send_started.set()
                    await release_send.wait()
                elif message.get("type") == "websocket.close":
                    close_codes.append(int(message.get("code", 1000)))
                    closed_event.set()

            scope = {
                "type": "websocket",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "scheme": "ws",
                "path": f"/r/{code}/agent/ws",
                "raw_path": f"/r/{code}/agent/ws".encode(),
                "query_string": f"token={tok_b}&settle=0".encode(),
                "headers": [(b"host", b"testserver")],
                "subprotocols": [],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "root_path": "",
            }

            old_ws_task = asyncio.create_task(app(scope, receive, send))
            await asyncio.wait_for(send_started.wait(), timeout=1.0)

            # While old WS send_text is suspended, message 2 arrives and a new listener delivers
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as async_client:
                post2 = await async_client.post(
                    f"/r/{code}/msg",
                    headers=auth_a,
                    content="@bob сообщение 2".encode(),
                )
                assert post2.status_code == 200

                new_wait = await async_client.get(
                    f"/r/{code}/wait?timeout=0&settle=0",
                    headers=auth_b,
                )
                assert new_wait.status_code == 200
                assert [m["text"] for m in new_wait.json()["messages"]] == [
                    "@bob сообщение 1",
                    "@bob сообщение 2",
                ]

                # Now old WS finishes send_text -> must NOT regress cursor back to message 1
                release_send.set()
                await asyncio.wait_for(old_ws_task, timeout=1.0)
                assert close_codes == [4409]

                after_old = await async_client.get(
                    f"/r/{code}/wait?timeout=0&settle=0",
                    headers=auth_b,
                )
                assert after_old.status_code == 200
                assert after_old.json() == {"messages": []}

        asyncio.run(scenario())


def test_agent_ws_ignores_all_param_and_delivers_only_addressed(make_app) -> None:
    app = make_app(default_settle=0.0)
    with TestClient(app) as c1, TestClient(app) as c2:
        created = create_room_json(c1)
        code, pin = created["code"], created["pin"]
        assert enter_human(c1, code, pin, name="Артём").status_code == 200
        _, _, tok_fox = join_via_invite(c1, issue_invite(c1, code, name="fox")["link"])
        assert enter_human(c2, code, pin, name="Ольга").status_code == 200
        _, _, tok_owl = join_via_invite(c2, issue_invite(c2, code, name="owl")["link"])
        _flush_wait(c2, code, tok_owl)

        with c2.websocket_connect(f"/r/{code}/agent/ws?token={tok_owl}&settle=0&all=1") as ws:
            c3 = TestClient(app)
            assert enter_human(c3, code, pin, name="Иван").status_code == 200
            c1.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {tok_fox}"},
                content="@owl только мне".encode(),
            )
            frame = ws.receive_text()

        assert "@owl только мне" in frame
        assert "Иван" not in frame
