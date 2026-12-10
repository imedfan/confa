import asyncio
import time

import httpx
from fastapi.testclient import TestClient

from tests.conftest import (
    TOKEN_RE,
    create_room_json,
    enter_human,
    invite_and_join_agent,
    invite_path_from_url,
)


def test_me_returns_short_5_to_7_lines_without_rules(make_app) -> None:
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
            inv_fox = (await client.post(f"/r/{code}/invite", json={"name": "fox"})).json()
            join_fox = await client.post(invite_path_from_url(inv_fox["link"]))
            assert join_fox.status_code == 200
            tok_fox = TOKEN_RE.search(join_fox.text).group(1)
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            assert (
                await client.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Ольга", "role": "фронт"},
                )
            ).status_code == 200
            inv_owl = (await client.post(f"/r/{code}/invite", json={"name": "owl"})).json()
            join_owl = await client.post(invite_path_from_url(inv_owl["link"]))
            assert join_owl.status_code == 200
            tok_owl = TOKEN_RE.search(join_owl.text).group(1)
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Clear owl's join announcement for fox so pending count starts at 0
            assert (
                await client.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            ).status_code == 200

            # Post one addressed message to owl
            assert (
                await client.post(
                    f"/r/{code}/msg",
                    headers=auth_fox,
                    content="@owl проверь лимиты".encode(),
                )
            ).status_code == 200

            me_busy = await client.get(f"/r/{code}/me", headers=auth_owl)
            assert me_busy.status_code == 200
            assert me_busy.headers["content-type"].startswith("text/plain")
            lines = me_busy.text.strip().splitlines()
            assert 5 <= len(lines) <= 7
            assert "@owl" in me_busy.text
            assert "Ольга (фронт)" in me_busy.text
            assert "занят" in me_busy.text
            assert "Слушатель сейчас: НЕ АКТИВЕН" in me_busy.text
            assert "Непрочитанных сообщений тебе: 1" in me_busy.text
            assert "Комната: активна" in me_busy.text
            for forbidden in (
                "=== ПРАВИЛА ===",
                "=== 1.",
                "Monitor",
                "PowerShell",
                "/wait",
                "curl",
            ):
                assert forbidden not in me_busy.text

            # While listening, /me reflects active listener and status «слушает»
            wait_task = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth_fox)
            )
            await asyncio.sleep(0.03)
            me_listening = await client.get(f"/r/{code}/me", headers=auth_fox)
            assert me_listening.status_code == 200
            assert 5 <= len(me_listening.text.strip().splitlines()) <= 7
            assert "@fox" in me_listening.text
            assert "Артём (бэк)" in me_listening.text
            assert "слушает" in me_listening.text
            assert "Слушатель сейчас: активен" in me_listening.text
            assert "Непрочитанных сообщений тебе: 0" in me_listening.text

            # Pause room -> /me shows pause status and wakes fox from wait
            assert (await client.post(f"/r/{code}/pause")).status_code == 200
            await wait_task
            me_paused = await client.get(f"/r/{code}/me", headers=auth_fox)
            assert me_paused.status_code == 200
            assert 5 <= len(me_paused.text.strip().splitlines()) <= 7
            assert "Комната: НА ПАУЗЕ" in me_paused.text
            assert "занят" in me_paused.text

    asyncio.run(scenario())


def test_me_requires_room_and_valid_token(client: TestClient) -> None:
    missing = client.get("/r/no-such-room/me")
    assert missing.status_code == 404
    assert missing.text == "Комнаты нет.\n"

    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]
    assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200
    _, _, tok = invite_and_join_agent(
        client, code, pin, name="fox", human_name="Ольга", human_role="фронт"
    )
    assert tok is not None

    no_auth = client.get(f"/r/{code}/me")
    assert no_auth.status_code == 401
    assert len(no_auth.text.strip().splitlines()) == 1

    bad_auth = client.get(f"/r/{code}/me", headers={"Authorization": "Bearer wrong"})
    assert bad_auth.status_code == 401
    assert len(bad_auth.text.strip().splitlines()) == 1


def test_members_lists_agents_with_human_and_status_and_requires_token(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
        ):
            r1 = (await c1.post("/rooms", json={})).json()
            r2 = (await c2.post("/rooms", json={})).json()
            code = r1["code"]
            pin = r1["pin"]

            assert (
                await c1.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Артём", "role": "бэк"},
                )
            ).status_code == 200
            inv_fox = (await c1.post(f"/r/{code}/invite", json={"name": "fox"})).json()
            tok_fox = TOKEN_RE.search(
                (await c1.post(invite_path_from_url(inv_fox["link"]))).text
            ).group(1)
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            assert (
                await c2.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Ольга", "role": ""},
                )
            ).status_code == 200
            inv_owl = (await c2.post(f"/r/{code}/invite", json={"name": "owl"})).json()
            tok_owl = TOKEN_RE.search(
                (await c2.post(invite_path_from_url(inv_owl["link"]))).text
            ).group(1)
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Agent in another room gets 401 for r1/members
            assert (
                await c2.post(
                    f"/r/{r2['code']}/enter",
                    json={"agent": "claude", "pin": r2["pin"], "name": "Иван", "role": "тест"},
                )
            ).status_code == 200
            inv_other = (await c2.post(f"/r/{r2['code']}/invite", json={"name": "bear"})).json()
            tok_other = TOKEN_RE.search(
                (await c2.post(invite_path_from_url(inv_other["link"]))).text
            ).group(1)

            missing_room = await c1.get("/r/no-such-room/members", headers=auth_fox)
            assert missing_room.status_code == 404
            assert missing_room.text == "Комнаты нет.\n"

            no_auth = await c1.get(f"/r/{code}/members")
            assert no_auth.status_code == 401
            assert len(no_auth.text.strip().splitlines()) == 1

            foreign_auth = await c1.get(
                f"/r/{code}/members",
                headers={"Authorization": f"Bearer {tok_other}"},
            )
            assert foreign_auth.status_code == 401
            assert len(foreign_auth.text.strip().splitlines()) == 1

            # Both busy before waiting
            before = await c1.get(f"/r/{code}/members", headers=auth_fox)
            assert before.status_code == 200
            assert before.headers["content-type"].startswith("text/plain")
            assert before.text == (
                "@fox — claude — Артём (бэк) — занят\n@owl — claude — Ольга — занят\n"
            )

            # Flush owl's queue (none) and start waiting as owl
            wait_owl = asyncio.create_task(
                c2.get(f"/r/{code}/wait?timeout=0.3&settle=0", headers=auth_owl)
            )
            await asyncio.sleep(0.03)

            during = await c1.get(f"/r/{code}/members", headers=auth_fox)
            assert during.status_code == 200
            assert during.text == (
                "@fox — claude — Артём (бэк) — занят\n@owl — claude — Ольга — слушает\n"
            )

            await wait_owl

            after = await c1.get(f"/r/{code}/members", headers=auth_fox)
            assert after.status_code == 200
            assert after.text == (
                "@fox — claude — Артём (бэк) — занят\n@owl — claude — Ольга — занят\n"
            )

    asyncio.run(scenario())


def test_status_change_creates_no_messages_and_does_not_wake_other_agents(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
        ):
            created = (await c1.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            assert (
                await c1.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Артём", "role": "бэк"},
                )
            ).status_code == 200
            inv_fox = (await c1.post(f"/r/{code}/invite", json={"name": "fox"})).json()
            tok_fox = TOKEN_RE.search(
                (await c1.post(invite_path_from_url(inv_fox["link"]))).text
            ).group(1)
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            assert (
                await c2.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Ольга", "role": "фронт"},
                )
            ).status_code == 200
            inv_owl = (await c2.post(f"/r/{code}/invite", json={"name": "owl"})).json()
            tok_owl = TOKEN_RE.search(
                (await c2.post(invite_path_from_url(inv_owl["link"]))).text
            ).group(1)
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Advance cursors past join announcements
            assert (
                await c1.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            ).status_code == 200
            assert (
                await c2.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_owl)
            ).status_code == 200

            history_before = (await c1.get(f"/r/{code}/history", headers=auth_fox)).json()[
                "messages"
            ]

            started = time.monotonic()
            fox_wait = asyncio.create_task(
                c1.get(f"/r/{code}/wait?timeout=0.3&settle=0", headers=auth_fox)
            )
            await asyncio.sleep(0.03)

            # Owl toggles busy -> listening -> busy while fox is waiting
            owl_wait = asyncio.create_task(
                c2.get(f"/r/{code}/wait?timeout=0.08&settle=0", headers=auth_owl)
            )
            await asyncio.sleep(0.02)

            feed_during = (await c1.get(f"/r/{code}/feed")).json()
            statuses_during = {a["name"]: a["status"] for a in feed_during["agents"]}
            assert statuses_during == {"fox": "слушает", "owl": "слушает"}

            owl_resp = await owl_wait
            assert owl_resp.status_code == 200
            assert owl_resp.json() == {"messages": []}

            feed_owl_done = (await c1.get(f"/r/{code}/feed")).json()
            statuses_owl_done = {a["name"]: a["status"] for a in feed_owl_done["agents"]}
            assert statuses_owl_done == {"fox": "слушает", "owl": "занят"}

            fox_resp = await fox_wait
            elapsed = time.monotonic() - started
            assert fox_resp.status_code == 200
            assert fox_resp.json() == {"messages": []}
            assert elapsed >= 0.25

            history_after = (await c1.get(f"/r/{code}/history", headers=auth_fox)).json()[
                "messages"
            ]
            assert len(history_after) == len(history_before)

            feed_after = (await c1.get(f"/r/{code}/feed")).json()
            statuses_after = {a["name"]: a["status"] for a in feed_after["agents"]}
            assert statuses_after == {"fox": "занят", "owl": "занят"}

    asyncio.run(scenario())


def test_post_msg_warns_about_busy_recipients_and_unknown_mentions(make_app) -> None:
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

            async def join(
                c: httpx.AsyncClient,
                agent_name: str,
                human_name: str,
                human_role: str,
            ) -> dict[str, str]:
                assert (
                    await c.post(
                        f"/r/{code}/enter",
                        json={
                            "agent": "claude",
                            "pin": pin,
                            "name": human_name,
                            "role": human_role,
                        },
                    )
                ).status_code == 200
                inv = (await c.post(f"/r/{code}/invite", json={"name": agent_name})).json()
                joined = await c.post(invite_path_from_url(inv["link"]))
                assert joined.status_code == 200
                tok = TOKEN_RE.search(joined.text).group(1)
                return {"Authorization": f"Bearer {tok}"}

            auth_fox = await join(c1, "fox", "Артём", "бэк")
            auth_owl = await join(c2, "owl", "Ольга", "фронт")
            auth_wolf = await join(c3, "wolf", "Иван", "тест")

            # Flush initial join announcements
            for c, auth in ((c1, auth_fox), (c2, auth_owl), (c3, auth_wolf)):
                assert (
                    await c.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth)
                ).status_code == 200

            # 1) Direct mention of busy @owl warns and message still waits for owl
            busy_resp = await c1.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="@owl посмотри лимиты".encode(),
            )
            assert busy_resp.status_code == 200
            assert "@owl сейчас занят, получит, когда вернётся" in busy_resp.text

            # Owl returns and receives the queued message
            owl_got = await c2.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_owl)
            assert [m["text"] for m in owl_got.json()["messages"]] == ["@owl посмотри лимиты"]

            # 2) Direct mention while @owl IS listening gives no busy warning
            owl_wait = asyncio.create_task(
                c2.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth_owl)
            )
            await asyncio.sleep(0.03)
            listening_resp = await c1.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="@owl ты на месте?".encode(),
            )
            assert listening_resp.status_code == 200
            assert len(listening_resp.text.strip().splitlines()) == 1
            assert "занят" not in listening_resp.text
            assert (await owl_wait).status_code == 200

            # 3) reply_to a busy author warns without explicit @mention
            owl_post = await c2.post(
                f"/r/{code}/msg",
                headers=auth_owl,
                content="моё сообщение".encode(),
            )
            assert owl_post.status_code == 200
            owl_msg_id = int(owl_post.text.splitlines()[0].split("#")[1])

            reply_busy = await c1.post(
                f"/r/{code}/msg?reply_to={owl_msg_id}",
                headers=auth_fox,
                content="уточнение по нему".encode(),
            )
            assert reply_busy.status_code == 200
            assert "@owl сейчас занят, получит, когда вернётся" in reply_busy.text

            # 4) @all with wolf listening and owl busy warns only about owl (never fox itself)
            wolf_wait = asyncio.create_task(
                c3.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth_wolf)
            )
            await asyncio.sleep(0.03)
            all_partial = await c1.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="@all апдейт".encode(),
            )
            assert all_partial.status_code == 200
            assert "@owl сейчас занят, получит, когда вернётся" in all_partial.text
            assert "@wolf" not in all_partial.text
            assert "@fox" not in all_partial.text
            assert (await wolf_wait).status_code == 200

            # 5) Multiple busy recipients + unknown name warns about both
            both_busy_and_unknown = await c1.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="@owl @wolf @ghost ау".encode(),
            )
            assert both_busy_and_unknown.status_code == 200
            assert "@owl" in both_busy_and_unknown.text
            assert "@wolf" in both_busy_and_unknown.text
            assert "занят" in both_busy_and_unknown.text
            assert "Внимание: в комнате нет @ghost. Участники: @fox, @owl, @wolf" in (
                both_busy_and_unknown.text
            )

            # 6) Message addressing no one or only self emits no warnings
            self_only = await c1.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="@fox заметка себе".encode(),
            )
            assert self_only.status_code == 200
            assert len(self_only.text.strip().splitlines()) == 1

    asyncio.run(scenario())


def test_agent_api_errors_are_single_line_with_hint_and_no_rules(make_app) -> None:
    app = make_app(max_text_length=15, max_wait_timeout=0.2)

    def assert_one_line_error(resp: httpx.Response, expected_status: int) -> None:
        assert resp.status_code == expected_status
        assert resp.headers["content-type"].startswith("text/plain")
        lines = resp.text.strip().splitlines()
        assert len(lines) == 1
        assert len(lines[0]) > 0
        for forbidden in ("=== ПРАВИЛА ===", "=== 1.", "Monitor", "PowerShell", "heredoc"):
            assert forbidden not in resp.text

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
            inv = (await client.post(f"/r/{code}/invite", json={"name": "fox"})).json()
            inv_path = invite_path_from_url(inv["link"])

            # Bad name (400)
            bad_name = await client.post(inv_path, data={"name": "all"})
            assert_one_line_error(bad_name, 400)
            assert "2–48" in bad_name.text

            joined = await client.post(inv_path)
            assert joined.status_code == 200
            tok = TOKEN_RE.search(joined.text).group(1)
            auth = {"Authorization": f"Bearer {tok}"}

            # 401 across all agent endpoints (missing and wrong token)
            for method, path in (
                ("GET", f"/r/{code}/me"),
                ("GET", f"/r/{code}/members"),
                ("GET", f"/r/{code}/rules"),
                ("GET", f"/r/{code}/history?format=text"),
                ("GET", f"/r/{code}/wait?timeout=0"),
                ("POST", f"/r/{code}/msg"),
            ):
                missing_tok = await client.request(method, path)
                assert_one_line_error(missing_tok, 401)
                assert "Authorization: Bearer" in missing_tok.text

                bad_tok = await client.request(
                    method, path, headers={"Authorization": "Bearer invalid"}
                )
                assert_one_line_error(bad_tok, 401)
                assert "Authorization: Bearer" in bad_tok.text

            # 404 for nonexistent room across agent endpoints and unknown invitation
            for method, path in (
                ("GET", "/r/missing-room/me"),
                ("GET", "/r/missing-room/members"),
                ("GET", "/r/missing-room/rules"),
                ("GET", "/r/missing-room/history"),
                ("GET", "/r/missing-room/wait"),
                ("POST", "/r/missing-room/msg"),
                ("GET", "/r/missing-room/invite/abc"),
                ("POST", "/r/missing-room/invite/abc"),
            ):
                not_found = await client.request(method, path, headers=auth)
                assert_one_line_error(not_found, 404)
                assert "Комнаты нет" in not_found.text

            unknown_inv = await client.get(f"/r/{code}/invite/no-such-code")
            assert_one_line_error(unknown_inv, 404)

            # 409 superseded listener
            first_wait = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=5&settle=0", headers=auth)
            )
            await asyncio.sleep(0.03)
            second_wait = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=0.05&settle=0", headers=auth)
            )
            superseded = await first_wait
            assert_one_line_error(superseded, 409)
            assert "слушатель" in superseded.text.lower()
            await second_wait

            # 400 / 413 invalid params
            for bad_query in ("timeout=abc", "timeout=inf", "settle=nan", "settle=-inf"):
                bad_wait = await client.get(f"/r/{code}/wait?{bad_query}", headers=auth)
                assert_one_line_error(bad_wait, 400)
                assert "числа" in bad_wait.text

            assert_one_line_error(
                await client.post(f"/r/{code}/msg", headers=auth, content=b"   "),
                400,
            )
            assert_one_line_error(
                await client.post(
                    f"/r/{code}/msg?reply_to=999", headers=auth, content="привет".encode()
                ),
                400,
            )
            assert_one_line_error(
                await client.post(f"/r/{code}/msg", headers=auth, content=("а" * 20).encode()),
                413,
            )

            # 423 paused room
            assert (await client.post(f"/r/{code}/pause")).status_code == 200
            paused = await client.post(f"/r/{code}/msg", headers=auth, content="текст".encode())
            assert_one_line_error(paused, 423)
            assert "паузе" in paused.text.lower()

    asyncio.run(scenario())
