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
    issue_invite,
    join_via_invite,
)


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
        json={"agent": "claude", "pin": pin, "name": human_name, "role": human_role},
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


def test_agent_leave_revokes_token_announces_with_all_and_ends_active_wait_with_410(
    make_app,
) -> None:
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

            tok_fox, inv_fox_link = await _enter_and_join(c1, code, pin, "Артём", "бэк", "fox")
            tok_owl, _ = await _enter_and_join(c2, code, pin, "Ольга", "фронт", "owl")
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Unauthenticated / unknown room leave checks
            no_auth = await c1.post(f"/r/{code}/leave")
            assert no_auth.status_code == 401
            assert len(no_auth.text.strip().splitlines()) == 1

            bad_auth = await c1.post(
                f"/r/{code}/leave",
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert bad_auth.status_code == 401
            assert len(bad_auth.text.strip().splitlines()) == 1

            missing_room = await c1.post("/r/no-such-room/leave", headers=auth_fox)
            assert missing_room.status_code == 404
            assert missing_room.text == "Комнаты нет.\n"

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

            leave_resp = await c1.post(f"/r/{code}/leave", headers=auth_fox)
            assert leave_resp.status_code == 200
            assert leave_resp.headers["content-type"].startswith("text/plain")
            assert len(leave_resp.text.strip().splitlines()) == 1
            assert "вышел" in leave_resp.text.lower()

            fox_wait_resp = await fox_wait
            owl_wait_resp = await owl_wait
            assert time.monotonic() - started < 1.5

            _assert_one_line_410(fox_wait_resp, "ты вышел")
            reason_line = fox_wait_resp.text

            assert owl_wait_resp.status_code == 200
            msgs = owl_wait_resp.json()["messages"]
            assert len(msgs) == 1
            assert msgs[0]["kind"] == "system"
            assert msgs[0]["text"] == "@fox вышел"
            assert msgs[0]["mentions"] == ["all"]

            # Any subsequent command with the revoked token returns 410 with the same reason
            inv_fox_path = invite_path_from_url(inv_fox_link)
            for method, path in (
                ("GET", f"/r/{code}/wait?timeout=0&settle=0"),
                ("POST", f"/r/{code}/msg"),
                ("GET", f"/r/{code}/me"),
                ("GET", f"/r/{code}/members"),
                ("GET", f"/r/{code}/history"),
                ("GET", f"/r/{code}/history?format=text"),
                ("GET", f"/r/{code}/rules"),
                ("POST", f"/r/{code}/leave"),
                ("POST", inv_fox_path),
            ):
                resp = await c1.request(method, path, headers=auth_fox, content=b"hi")
                assert resp.status_code == 410
                assert resp.text == reason_line

    asyncio.run(scenario())


def test_human_disconnects_foreign_and_own_agent_keeps_humans_and_ends_wait_with_410(
    make_app,
) -> None:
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

            tok_fox, inv_fox_link = await _enter_and_join(c1, code, pin, "Артём", "бэк", "fox")
            tok_owl, _ = await _enter_and_join(c2, code, pin, "Ольга", "фронт", "owl")
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            # Auth / not-found validation on page disconnect endpoint
            assert (
                await anon.post(f"/r/{code}/agents/fox/disconnect", headers=auth_fox)
            ).status_code == 401
            assert (await c2.post("/r/no-such-room/agents/fox/disconnect")).status_code == 404
            assert (await c2.post(f"/r/{code}/agents/ghost/disconnect")).status_code == 404

            # Flush join announcements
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

            # Olga disconnects Artem's agent @fox
            disc_resp = await c2.post(f"/r/{code}/agents/fox/disconnect")
            assert disc_resp.status_code == 200

            fox_wait_resp = await fox_wait
            owl_wait_resp = await owl_wait
            assert time.monotonic() - started < 1.5

            _assert_one_line_410(fox_wait_resp, "тебя отключил человек: ольга (фронт)")
            reason_line = fox_wait_resp.text

            assert owl_wait_resp.status_code == 200
            msgs = owl_wait_resp.json()["messages"]
            assert len(msgs) == 1
            assert msgs[0]["kind"] == "system"
            assert msgs[0]["text"] == "@fox отключён: Ольга (фронт)"
            assert msgs[0]["mentions"] == ["all"]

            # Next commands with @fox token all return 410 with the same reason
            inv_fox_path = invite_path_from_url(inv_fox_link)
            for method, path in (
                ("GET", f"/r/{code}/wait?timeout=0&settle=0"),
                ("POST", f"/r/{code}/msg"),
                ("GET", f"/r/{code}/me"),
                ("GET", f"/r/{code}/members"),
                ("GET", f"/r/{code}/history"),
                ("GET", f"/r/{code}/rules"),
                ("POST", f"/r/{code}/leave"),
                ("POST", inv_fox_path),
            ):
                resp = await c1.request(method, path, headers=auth_fox, content=b"ping")
                assert resp.status_code == 410
                assert resp.text == reason_line

            # Disconnecting again returns 404 without adding a duplicate announcement
            hist_before = (await c2.get(f"/r/{code}/history", headers=auth_owl)).json()["messages"]
            second_disc = await c2.post(f"/r/{code}/agents/fox/disconnect")
            assert second_disc.status_code == 404
            hist_after = (await c2.get(f"/r/{code}/history", headers=auth_owl)).json()["messages"]
            assert len(hist_after) == len(hist_before)

            # Both humans remain participants; Olga still has @owl, Artem has no agent
            feed_olga = (await c2.get(f"/r/{code}/feed")).json()
            assert {h["label"] for h in feed_olga["humans"]} == {"Артём (бэк)", "Ольга (фронт)"}
            assert feed_olga["me"]["label"] == "Ольга (фронт)"
            assert feed_olga["me"]["agent"] == "owl"
            assert feed_olga["can_invite"] is False

            # Olga can also disconnect her own agent @owl and stay in the room
            disc_own = await c2.post(f"/r/{code}/agents/owl/disconnect")
            assert disc_own.status_code == 200

            owl_after = await c2.get(f"/r/{code}/me", headers=auth_owl)
            _assert_one_line_410(owl_after, "тебя отключил человек: ольга (фронт)")

            feed_olga_after = (await c2.get(f"/r/{code}/feed")).json()
            assert {h["label"] for h in feed_olga_after["humans"]} == {
                "Артём (бэк)",
                "Ольга (фронт)",
            }
            assert feed_olga_after["me"]["agent"] is None
            assert feed_olga_after["can_invite"] is True
            assert feed_olga_after["agents"] == []
            assert any(
                m["kind"] == "system"
                and m["text"] == "@owl отключён: Ольга (фронт)"
                and m["mentions"] == ["all"]
                for m in feed_olga_after["messages"]
            )

    asyncio.run(scenario())


def test_departed_agent_discards_unread_messages_during_settle_and_while_busy(make_app) -> None:
    app = make_app(default_settle=0.4)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
        ):
            created = (await c1.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]

            tok_fox, _ = await _enter_and_join(c1, code, pin, "Артём", "бэк", "fox")
            tok_owl, _ = await _enter_and_join(c2, code, pin, "Ольга", "фронт", "owl")
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            assert (
                await c1.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            ).status_code == 200

            # Unread message arrives while @fox is busy, then @fox leaves -> discarded, 410
            assert (
                await c2.post(
                    f"/r/{code}/msg",
                    headers=auth_owl,
                    content="@fox сообщение пока занят".encode(),
                )
            ).status_code == 200
            assert (await c1.post(f"/r/{code}/leave", headers=auth_fox)).status_code == 200
            after_leave = await c1.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            _assert_one_line_410(after_leave, "ты вышел")

            # New agent @wolf enters settle window with an unread message, then is disconnected
            inv_wolf = (await c1.post(f"/r/{code}/invite", json={"name": "wolf"})).json()
            join_wolf = await c1.post(invite_path_from_url(inv_wolf["link"]))
            assert join_wolf.status_code == 200
            tok_wolf = TOKEN_RE.search(join_wolf.text).group(1)
            auth_wolf = {"Authorization": f"Bearer {tok_wolf}"}

            started = time.monotonic()
            wolf_wait = asyncio.create_task(
                c1.get(f"/r/{code}/wait?timeout=5&settle=0.5", headers=auth_wolf)
            )
            await asyncio.sleep(0.03)

            # Trigger settle window for @wolf
            assert (
                await c2.post(
                    f"/r/{code}/msg",
                    headers=auth_owl,
                    content="@wolf сообщение в окне settle".encode(),
                )
            ).status_code == 200
            await asyncio.sleep(0.03)

            # Disconnect @wolf while settle window is active
            assert (await c2.post(f"/r/{code}/agents/wolf/disconnect")).status_code == 200
            wolf_resp = await wolf_wait
            assert time.monotonic() - started < 0.4
            _assert_one_line_410(wolf_resp, "тебя отключил человек: ольга (фронт)")

    asyncio.run(scenario())


def test_departed_agent_disappears_from_members_feed_and_addressing_warnings(make_app) -> None:
    app = make_app()
    with TestClient(app) as h1, TestClient(app) as h2:
        created = create_room_json(h1)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(h1, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(h2, code, pin, name="Ольга", role="фронт").status_code == 200

        inv_fox = issue_invite(h1, code, name="fox")
        _, _, tok_fox = join_via_invite(h1, inv_fox["link"])
        inv_owl = issue_invite(h2, code, name="owl")
        _, _, tok_owl = join_via_invite(h2, inv_owl["link"])
        assert tok_fox is not None
        assert tok_owl is not None
        auth_fox = {"Authorization": f"Bearer {tok_fox}"}
        auth_owl = {"Authorization": f"Bearer {tok_owl}"}

        fox_post = h1.post(f"/r/{code}/msg", headers=auth_fox, content="привет до выхода".encode())
        assert fox_post.status_code == 200
        fox_msg_id = int(fox_post.text.splitlines()[0].split("#")[1])

        assert h1.post(f"/r/{code}/leave", headers=auth_fox).status_code == 200

        # Gone from /members
        members = h2.get(f"/r/{code}/members", headers=auth_owl)
        assert members.status_code == 200
        assert "@fox" not in members.text
        assert members.text == "@owl — claude — Ольга (фронт) — занят\n"

        # Gone from /feed
        feed = h1.get(f"/r/{code}/feed").json()
        assert [a["name"] for a in feed["agents"]] == ["owl"]
        assert feed["me"]["agent"] is None
        artem_entry = next(h for h in feed["humans"] if h["label"] == "Артём (бэк)")
        assert artem_entry["agent"] is None

        # Mentioning @fox treats it as absent from the room, not busy
        mention_fox = h2.post(f"/r/{code}/msg", headers=auth_owl, content="@fox ты тут?".encode())
        assert mention_fox.status_code == 200
        assert "сейчас занят" not in mention_fox.text
        assert "Внимание: в комнате нет @fox. Участники: @owl\n" in mention_fox.text

        # Unknown mention warning lists only remaining members
        mention_ghost = h2.post(f"/r/{code}/msg", headers=auth_owl, content="@ghost ау".encode())
        assert mention_ghost.status_code == 200
        assert "Внимание: в комнате нет @ghost. Участники: @owl\n" in mention_ghost.text

        # Replying to @fox's old message and sending @all do not treat @fox as an addressee
        reply_fox = h2.post(
            f"/r/{code}/msg?reply_to={fox_msg_id}",
            headers=auth_owl,
            content="ответ вдогонку".encode(),
        )
        assert reply_fox.status_code == 200
        assert len(reply_fox.text.strip().splitlines()) == 1
        assert "занят" not in reply_fox.text

        all_msg = h2.post(f"/r/{code}/msg", headers=auth_owl, content="@all проверка".encode())
        assert all_msg.status_code == 200
        assert len(all_msg.text.strip().splitlines()) == 1
        assert "занят" not in all_msg.text


def test_departed_agent_name_stays_taken_and_human_can_invite_again(make_app) -> None:
    app = make_app()
    with TestClient(app) as h1, TestClient(app) as h2:
        created = create_room_json(h1)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(h1, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(h2, code, pin, name="Ольга", role="фронт").status_code == 200

        first_suggested = h1.get(f"/r/{code}/feed").json()["suggested_agent_name"]
        inv1 = issue_invite(h1, code)
        assert inv1["name"] == first_suggested
        _, _, tok1 = join_via_invite(h1, inv1["link"])
        assert tok1 is not None

        assert h1.get(f"/r/{code}/feed").json()["can_invite"] is False
        assert h1.post(f"/r/{code}/invite", json={}).status_code == 409

        # Agent leaves -> human can invite again, old name stays reserved and unsuggested
        assert (
            h1.post(f"/r/{code}/leave", headers={"Authorization": f"Bearer {tok1}"}).status_code
            == 200
        )

        feed_after_leave = h1.get(f"/r/{code}/feed").json()
        assert feed_after_leave["can_invite"] is True
        assert feed_after_leave["me"]["agent"] is None
        assert feed_after_leave["suggested_agent_name"] != first_suggested

        # Neither human can create an invitation with the departed agent's name
        assert h1.post(f"/r/{code}/invite", json={"name": first_suggested}).status_code == 409
        assert h2.post(f"/r/{code}/invite", json={"name": first_suggested}).status_code == 409

        # Human 1 issues a new invitation (default suggestion != departed name)
        inv2 = issue_invite(h1, code)
        second_name = inv2["name"]
        assert second_name != first_suggested

        # New agent cannot pick the departed agent's name on POST join
        taken_status, taken_text, _ = join_via_invite(h1, inv2["link"], name=first_suggested)
        assert taken_status == 409
        assert len(taken_text.strip().splitlines()) == 1

        # Joining with the new name succeeds and locks invite again
        join2_status, join2_text, tok2 = join_via_invite(h1, inv2["link"])
        assert join2_status == 200
        assert tok2 is not None
        assert f"@{second_name} — claude — Артём (бэк)" in join2_text
        assert h1.get(f"/r/{code}/feed").json()["can_invite"] is False

        # Human 2 disconnects Human 1's second agent -> Human 1 can invite again, both names taken
        assert h2.post(f"/r/{code}/agents/{second_name}/disconnect").status_code == 200
        feed_after_disc = h1.get(f"/r/{code}/feed").json()
        assert feed_after_disc["can_invite"] is True
        assert feed_after_disc["suggested_agent_name"] not in {first_suggested, second_name}
        assert h1.post(f"/r/{code}/invite", json={"name": second_name}).status_code == 409

        inv3 = issue_invite(h1, code)
        assert inv3["name"] not in {first_suggested, second_name}


def test_rules_listener_commands_print_stop_reason_and_include_leave_without_kill(
    client: TestClient,
) -> None:
    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]
    assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200
    inv = issue_invite(client, code, name="fox")
    _, _, tok = join_via_invite(client, inv["link"])
    assert tok is not None

    rules = client.get(f"/r/{code}/rules", headers={"Authorization": f"Bearer {tok}"})
    assert rules.status_code == 200
    assert rules.headers["content-type"].startswith("text/plain")

    # Leave command with token is present and stops listener without kill
    assert f'POST -H "Authorization: Bearer {tok}" "{created["link"]}/leave"' in rules.text
    assert "pkill" not in rules.text

    for agent, name in (("claude", "owl"), ("cursor", "wolf"), ("codex", "lynx")):
        _, _, agent_tok = invite_and_join_agent(
            client, code, pin, name=name, human_name="Ольга", agent=agent
        )
        listener = client.get(
            f"/r/{code}/rules/listener", headers={"Authorization": f"Bearer {agent_tok}"}
        )
        assert listener.status_code == 200
        text = listener.text

        # No silent -sf that swallows 410/409 reason body; loops print it before exiting
        assert "curl -sf" not in text
        assert "curl.exe -sf" not in text
        assert text.count("--fail-with-body") >= 2
        assert "СЛУШАТЕЛЬ ОСТАНОВЛЕН" in text
        assert "pkill" not in text
        if agent == "cursor":
            assert '[ -n "$out" ] && printf' in text
            assert "if ($o) { $o }" in text
