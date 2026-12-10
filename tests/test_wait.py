import asyncio
import contextlib
import re
import time

import httpx
from fastapi.testclient import TestClient

from tests.conftest import (
    TOKEN_RE,
    create_room_json,
    invite_and_join_agent,
    invite_path_from_url,
)

AUTH_REQUIRED_GET = (
    "Нужен заголовок Authorization: Bearer <токен>. Токен выдаётся при входе по приглашению.\n"
)


async def _async_setup_room(
    client: httpx.AsyncClient,
    *names: str,
) -> tuple[str, dict[str, str]]:
    room_resp = await client.post("/rooms", json={})
    assert room_resp.status_code == 201
    created = room_resp.json()
    room_code = created["code"]
    pin = created["pin"]
    tokens: dict[str, str] = {}
    for idx, name in enumerate(names):
        enter_resp = await client.post(
            f"/r/{room_code}/enter",
            json={"pin": pin, "name": f"Участник {idx + 1}", "role": "команда"},
        )
        assert enter_resp.status_code == 200
        inv_resp = await client.post(f"/r/{room_code}/invite", json={"name": name})
        assert inv_resp.status_code == 201
        inv_path = invite_path_from_url(inv_resp.json()["link"])
        join_resp = await client.post(inv_path)
        assert join_resp.status_code == 200
        match = TOKEN_RE.search(join_resp.text)
        assert match is not None
        tokens[name] = match.group(1)
    # Advance all cursors past initial join announcements
    for tok in tokens.values():
        await client.get(
            f"/r/{room_code}/wait?timeout=0&settle=0",
            headers={"Authorization": f"Bearer {tok}"},
        )
    return room_code, tokens


def test_wait_auth_validation_and_empty_timeout(client: TestClient) -> None:
    created = create_room_json(client)
    room_id = created["code"]
    _, _, tok_a = invite_and_join_agent(client, room_id, created["pin"], name="alice")
    assert tok_a is not None
    headers = {"Authorization": f"Bearer {tok_a}"}

    no_auth = client.get(f"/r/{room_id}/wait")
    assert no_auth.status_code == 401
    assert no_auth.text == AUTH_REQUIRED_GET

    bad_timeout = client.get(f"/r/{room_id}/wait?timeout=abc", headers=headers)
    assert bad_timeout.status_code == 400
    assert bad_timeout.text == "timeout и settle — числа в секундах\n"

    bad_settle = client.get(f"/r/{room_id}/wait?settle=nan", headers=headers)
    assert bad_settle.status_code == 400
    assert bad_settle.text == "timeout и settle — числа в секундах\n"

    empty_text = client.get(
        f"/r/{room_id}/wait?timeout=0&settle=0&format=text",
        headers=headers,
    )
    assert empty_text.status_code == 200
    assert empty_text.headers["content-type"].startswith("text/plain")
    assert empty_text.text == ""

    empty_json = client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=headers)
    assert empty_json.status_code == 200
    assert empty_json.json() == {"messages": []}


def test_wait_addressing_mentions_all_reply_to_and_no_self_delivery(
    client: TestClient,
) -> None:
    created = create_room_json(client)
    room_id = created["code"]
    pin = created["pin"]
    _, _, tok_a = invite_and_join_agent(
        client, room_id, pin, name="alice", human_name="Артём", human_role="бэк"
    )
    _, _, tok_b = invite_and_join_agent(
        client, room_id, pin, name="bob", human_name="Ольга", human_role="фронт"
    )
    _, _, tok_c = invite_and_join_agent(
        client, room_id, pin, name="charlie", human_name="Иван", human_role="тест"
    )
    assert tok_a is not None
    assert tok_b is not None
    assert tok_c is not None
    auth_a = {"Authorization": f"Bearer {tok_a}"}
    auth_b = {"Authorization": f"Bearer {tok_b}"}
    auth_c = {"Authorization": f"Bearer {tok_c}"}

    # Flush initial join announcements for alice & bob
    alice_joins = client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=auth_a).json()
    assert [m["text"] for m in alice_joins["messages"]] == [
        "@bob вошёл — Ольга (фронт)",
        "@charlie вошёл — Иван (тест)",
    ]
    bob_joins = client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=auth_b).json()
    assert [m["text"] for m in bob_joins["messages"]] == ["@charlie вошёл — Иван (тест)"]

    # 1) alice mentions @BOB (case-insensitive)
    r_mention = client.post(f"/r/{room_id}/msg", headers=auth_a, content="@BOB вопрос".encode())
    assert r_mention.status_code == 200
    # 2) alice posts @all (should reach bob & charlie, NOT alice)
    assert (
        client.post(f"/r/{room_id}/msg", headers=auth_a, content="@all общий".encode()).status_code
        == 200
    )
    # 3) alice mentions herself (should NOT reach alice)
    assert (
        client.post(f"/r/{room_id}/msg", headers=auth_a, content="@alice себе".encode()).status_code
        == 200
    )
    # 4) bob posts unaddressed message
    r_bob = client.post(f"/r/{room_id}/msg", headers=auth_b, content="мысль без адреса".encode())
    assert r_bob.status_code == 200
    bob_msg_id = int(r_bob.text.strip().split("#")[1])
    # 5) charlie replies to bob's message without mentioning @bob
    r_reply = client.post(
        f"/r/{room_id}/msg?reply_to={bob_msg_id}",
        headers=auth_c,
        content="согласен".encode(),
    )
    assert r_reply.status_code == 200

    # Alice receives nothing (her own @all and @alice are not delivered to her)
    alice_wait = client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=auth_a).json()
    assert alice_wait["messages"] == []

    # Bob receives @BOB, @all, and reply_to his message — NOT his own message
    bob_text = client.get(
        f"/r/{room_id}/wait?timeout=0&settle=0&format=text",
        headers=auth_b,
    )
    assert bob_text.status_code == 200
    bob_lines = bob_text.text.strip().splitlines()
    assert len(bob_lines) == 3
    assert "@alice — Артём (бэк): @BOB вопрос" in bob_lines[0]
    assert "@all общий" in bob_lines[1]
    assert re.search(rf"ответ на #{bob_msg_id} @bob: «мысль без адреса»\): согласен$", bob_lines[2])

    # Subsequent wait returns empty (cursor moved)
    assert client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=auth_b).json() == {
        "messages": []
    }

    # Charlie receives @all only (not @BOB, not his own reply)
    charlie_wait = client.get(f"/r/{room_id}/wait?timeout=0&settle=0", headers=auth_c).json()
    assert [m["text"] for m in charlie_wait["messages"]] == ["@all общий"]

    # With ?all=1, alice sees non-self messages posted after her cursor
    client.post(f"/r/{room_id}/msg", headers=auth_b, content="без упоминания".encode())
    alice_all = client.get(f"/r/{room_id}/wait?timeout=0&settle=0&all=1", headers=auth_a).json()
    assert any(m["text"] == "без упоминания" for m in alice_all["messages"])
    assert all(m["from"] != "alice" for m in alice_all["messages"])


def test_wait_settle_batches_messages_and_respects_cap(make_app) -> None:
    app = make_app(default_settle=0.08, settle_cap_multiplier=2.0)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            room_id, tokens = await _async_setup_room(client, "alice", "bob")
            auth_a = {"Authorization": f"Bearer {tokens['alice']}"}
            auth_b = {"Authorization": f"Bearer {tokens['bob']}"}

            wait_task = asyncio.create_task(
                client.get(
                    f"/r/{room_id}/wait?timeout=2&settle=0.08&format=text",
                    headers=auth_b,
                )
            )
            await asyncio.sleep(0.02)

            await client.post(f"/r/{room_id}/msg", headers=auth_a, content="@bob раз".encode())
            await asyncio.sleep(0.03)
            await client.post(f"/r/{room_id}/msg", headers=auth_a, content="@bob два".encode())

            resp = await wait_task
            assert resp.status_code == 200
            lines = resp.text.strip().splitlines()
            assert len(lines) == 2
            assert "@bob раз" in lines[0]
            assert "@bob два" in lines[1]

            # Verify settle cap stops waiting even under continuous messages
            started = time.monotonic()
            cap_task = asyncio.create_task(
                client.get(
                    f"/r/{room_id}/wait?timeout=2&settle=0.08",
                    headers=auth_b,
                )
            )
            await asyncio.sleep(0.02)
            for idx in range(6):
                await client.post(
                    f"/r/{room_id}/msg",
                    headers=auth_a,
                    content=f"@bob поток {idx}".encode(),
                )
                await asyncio.sleep(0.04)
            cap_resp = await cap_task
            elapsed = time.monotonic() - started
            assert cap_resp.status_code == 200
            assert len(cap_resp.json()["messages"]) >= 2
            assert elapsed < 0.6

    asyncio.run(scenario())


def test_wait_listening_status_and_superseding_returns_409(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            room_id, tokens = await _async_setup_room(client, "alice", "bob")
            auth_a = {"Authorization": f"Bearer {tokens['alice']}"}
            auth_b = {"Authorization": f"Bearer {tokens['bob']}"}

            first_wait = asyncio.create_task(
                client.get(f"/r/{room_id}/wait?timeout=5&settle=0", headers=auth_b)
            )
            await asyncio.sleep(0.03)

            me_while = await client.get(f"/r/{room_id}/me", headers=auth_b)
            assert "Слушатель сейчас: активен\n" in me_while.text
            feed_while = (await client.get(f"/r/{room_id}/feed")).json()
            bob_entry = next(a for a in feed_while["agents"] if a["name"] == "bob")
            assert bob_entry["listening"] is True

            second_wait = asyncio.create_task(
                client.get(f"/r/{room_id}/wait?timeout=2&settle=0", headers=auth_b)
            )

            first_resp = await first_wait
            assert first_resp.status_code == 409
            assert first_resp.text == "Запущен другой слушатель этого агента; этот остановлен.\n"

            await client.post(
                f"/r/{room_id}/msg",
                headers=auth_a,
                content="@bob новому слушателю".encode(),
            )
            second_resp = await second_wait
            assert second_resp.status_code == 200
            assert [m["text"] for m in second_resp.json()["messages"]] == ["@bob новому слушателю"]

            feed_after = (await client.get(f"/r/{room_id}/feed")).json()
            bob_after = next(a for a in feed_after["agents"] if a["name"] == "bob")
            assert bob_after["listening"] is False

    asyncio.run(scenario())


def test_aborted_wait_does_not_lose_messages(make_app) -> None:
    app = make_app(disconnect_poll_interval=0.02)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            room_id, tokens = await _async_setup_room(client, "alice", "bob")
            auth_a = {"Authorization": f"Bearer {tokens['alice']}"}
            auth_b = {"Authorization": f"Bearer {tokens['bob']}"}

            # Case 1: client cancels request during settle window
            aborted = asyncio.create_task(
                client.get(f"/r/{room_id}/wait?timeout=5&settle=0.3", headers=auth_b)
            )
            await asyncio.sleep(0.02)
            await client.post(
                f"/r/{room_id}/msg",
                headers=auth_a,
                content="@bob важное до обрыва".encode(),
            )
            await asyncio.sleep(0.03)
            aborted.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await aborted

            feed = (await client.get(f"/r/{room_id}/feed")).json()
            bob_entry = next(a for a in feed["agents"] if a["name"] == "bob")
            assert bob_entry["listening"] is False

            next_resp = await client.get(
                f"/r/{room_id}/wait?timeout=0&settle=0",
                headers=auth_b,
            )
            assert next_resp.status_code == 200
            assert [m["text"] for m in next_resp.json()["messages"]] == ["@bob важное до обрыва"]

            # Case 2: ASGI http.disconnect during settle preserves messages
            disconnect_event = asyncio.Event()
            sent_messages: list[dict[str, object]] = []
            body_sent = False

            async def receive() -> dict[str, object]:
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnect_event.wait()
                return {"type": "http.disconnect"}

            async def send(message: dict[str, object]) -> None:
                sent_messages.append(message)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": f"/r/{room_id}/wait",
                "raw_path": f"/r/{room_id}/wait".encode(),
                "query_string": b"timeout=5&settle=0.3",
                "headers": [
                    (b"host", b"testserver"),
                    (b"authorization", f"Bearer {tokens['bob']}".encode()),
                ],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "root_path": "",
            }

            asgi_task = asyncio.create_task(app(scope, receive, send))
            await asyncio.sleep(0.02)
            await client.post(
                f"/r/{room_id}/msg",
                headers=auth_a,
                content="@bob до http.disconnect".encode(),
            )
            await asyncio.sleep(0.02)
            disconnect_event.set()
            await asyncio.wait_for(asgi_task, timeout=1.0)

            after_disconnect = await client.get(
                f"/r/{room_id}/wait?timeout=0&settle=0",
                headers=auth_b,
            )
            assert after_disconnect.status_code == 200
            assert [m["text"] for m in after_disconnect.json()["messages"]] == [
                "@bob до http.disconnect"
            ]

    asyncio.run(scenario())
