import asyncio
import re
import time

import httpx
from fastapi.testclient import TestClient

from tests.conftest import TOKEN_RE, create_room_json, enter_human, invite_path_from_url

HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml"}
INVITE_POST_RE = re.compile(r'POST "([^"]+)"')
RULES_URL_RE = re.compile(r'"(https?://[^"]+/rules)"')


def _path_from_url(url: str) -> str:
    return invite_path_from_url(url)


def test_issue_invitation_default_animal_and_custom_name(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]
    assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200

    feed = client.get(f"/r/{code}/feed").json()
    suggested = feed["suggested_agent_name"]
    assert re.fullmatch(r"[a-z]{2,20}", suggested)
    assert feed["me"]["agent"] is None
    assert feed["can_invite"] is True

    default_resp = client.post(f"/r/{code}/invite", json={})
    assert default_resp.status_code == 201
    default_data = default_resp.json()
    assert default_data["name"] == suggested
    assert default_data["link"].startswith(f"{created['link']}/invite/")
    assert default_data["link"] in default_data["prompt"]
    assert "curl" in default_data["prompt"]
    assert 2 <= len(default_data["prompt"].strip().splitlines()) <= 3

    custom_resp = client.post(f"/r/{code}/invite", json={"name": "  @Custom-Fox-2  "})
    assert custom_resp.status_code == 201
    custom_data = custom_resp.json()
    assert custom_data["name"] == "custom-fox-2"
    assert custom_data["link"] != default_data["link"]
    assert custom_data["link"] in custom_data["prompt"]

    bad_name = client.post(f"/r/{code}/invite", json={"name": "bad_name"})
    assert bad_name.status_code == 400
    assert "error" in bad_name.json()


def test_reissue_invitation_cancels_previous_invitation(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    assert enter_human(client, code, created["pin"], name="Артём", role="бэк").status_code == 200

    first = client.post(f"/r/{code}/invite", json={"name": "fox"}).json()
    second = client.post(f"/r/{code}/invite", json={"name": "owl"}).json()
    assert first["link"] != second["link"]

    old_get = client.get(_path_from_url(first["link"]))
    assert old_get.status_code == 410
    assert old_get.headers["content-type"].startswith("text/plain")
    assert len(old_get.text.strip().splitlines()) == 1

    old_post = client.post(_path_from_url(first["link"]))
    assert old_post.status_code == 410
    assert old_post.headers["content-type"].startswith("text/plain")
    assert len(old_post.text.strip().splitlines()) == 1

    new_post = client.post(_path_from_url(second["link"]))
    assert new_post.status_code == 200
    assert "@owl — claude — Артём (бэк)" in new_post.text


def test_cannot_issue_invitation_while_human_has_agent_in_room(make_app) -> None:
    app = make_app()
    with TestClient(app) as human_one, TestClient(app) as human_two:
        created = create_room_json(human_one)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(human_one, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(human_two, code, pin, name="Ольга", role="фронт").status_code == 200

        inv1 = human_one.post(f"/r/{code}/invite", json={}).json()
        first_animal = inv1["name"]
        join1 = human_one.post(_path_from_url(inv1["link"]))
        assert join1.status_code == 200

        feed_one = human_one.get(f"/r/{code}/feed").json()
        assert feed_one["me"]["agent"] == first_animal
        assert feed_one["can_invite"] is False

        rejected = human_one.post(f"/r/{code}/invite", json={"name": "wolf"})
        assert rejected.status_code == 409
        assert "error" in rejected.json()

        page_html = human_one.get(f"/r/{code}", headers=HTML_HEADERS)
        assert page_html.status_code == 200
        assert "Пригласить агента" in page_html.text

        # Second human in the same room can still invite and gets a different free animal
        feed_two = human_two.get(f"/r/{code}/feed").json()
        assert feed_two["me"]["agent"] is None
        assert feed_two["can_invite"] is True
        assert feed_two["suggested_agent_name"] != first_animal

        inv2_resp = human_two.post(f"/r/{code}/invite", json={})
        assert inv2_resp.status_code == 201
        assert inv2_resp.json()["name"] != first_animal


def test_get_invitation_has_no_side_effects_and_shows_join_command(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    assert enter_human(client, code, created["pin"], name="Артём", role="бэк").status_code == 200

    inv = client.post(f"/r/{code}/invite", json={"name": "fox"}).json()
    invite_path = _path_from_url(inv["link"])
    messages_before = len(client.get(f"/r/{code}/feed").json()["messages"])

    first_get = client.get(invite_path)
    assert first_get.status_code == 200
    assert first_get.headers["content-type"].startswith("text/plain")
    assert first_get.headers["cache-control"] == "no-store"
    assert "Артём (бэк)" in first_get.text
    assert "@fox" in first_get.text
    assert "name=fox" in first_get.text
    assert "другое имя" in first_get.text.lower()
    post_match = INVITE_POST_RE.search(first_get.text)
    assert post_match is not None
    assert post_match.group(1) == inv["link"]

    second_get = client.get(invite_path)
    assert second_get.status_code == 200
    assert second_get.text == first_get.text

    feed_after = client.get(f"/r/{code}/feed").json()
    assert feed_after["agents"] == []
    assert len(feed_after["messages"]) == messages_before


def test_post_join_name_selection_validation_and_short_response(make_app) -> None:
    app = make_app()
    with TestClient(app) as human_one, TestClient(app) as human_two:
        created = create_room_json(human_one)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(human_one, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(human_two, code, pin, name="Ольга", role="фронт").status_code == 200

        inv1 = human_one.post(f"/r/{code}/invite", json={"name": "fox"}).json()
        inv1_path = _path_from_url(inv1["link"])

        for bad_name in ("a", "all", "system", "иван", "-start", "bad_name", "a b", "a" * 49):
            bad_resp = human_one.post(inv1_path, data={"name": bad_name})
            assert bad_resp.status_code == 400
            assert bad_resp.headers["content-type"].startswith("text/plain")
            assert len(bad_resp.text.strip().splitlines()) == 1

        # POST without name takes the suggested name even after invalid attempts
        joined1 = human_one.post(inv1_path)
        assert joined1.status_code == 200
        assert joined1.headers["content-type"].startswith("text/plain")
        assert "@fox — claude — Артём (бэк)" in joined1.text
        tok1_match = TOKEN_RE.search(joined1.text)
        assert tok1_match is not None
        rules_match = RULES_URL_RE.search(joined1.text)
        assert rules_match is not None
        assert rules_match.group(1) == f"{created['link']}/rules"
        assert "=== ПРАВИЛА ===" not in joined1.text
        assert "=== 1. ПРАВИЛА ПОВЕДЕНИЯ ===" not in joined1.text
        assert "Monitor" not in joined1.text
        assert "/wait" not in joined1.text

        # Second agent chooses a custom name; taken name fails in one line and leaves invite active
        inv2 = human_two.post(f"/r/{code}/invite", json={"name": "owl"}).json()
        inv2_path = _path_from_url(inv2["link"])

        taken = human_two.post(inv2_path, data={"name": "fox"})
        assert taken.status_code == 409
        assert taken.headers["content-type"].startswith("text/plain")
        assert len(taken.text.strip().splitlines()) == 1
        assert "@fox" in taken.text

        joined2 = human_two.post(inv2_path, data={"name": "  @Wolf-7 "})
        assert joined2.status_code == 200
        assert "@wolf-7 — claude — Ольга (фронт)" in joined2.text
        assert "@fox — claude — Артём (бэк)" in joined2.text
        assert TOKEN_RE.search(joined2.text) is not None


def test_reconnect_with_token_rejects_used_without_token_and_forbids_rename(make_app) -> None:
    app = make_app()
    with TestClient(app) as human_one, TestClient(app) as human_two:
        created = create_room_json(human_one)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(human_one, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(human_two, code, pin, name="Ольга", role="фронт").status_code == 200

        inv1 = human_one.post(f"/r/{code}/invite", json={"name": "fox"}).json()
        inv1_path = _path_from_url(inv1["link"])
        first_join = human_one.post(inv1_path)
        assert first_join.status_code == 200
        tok_match = TOKEN_RE.search(first_join.text)
        assert tok_match is not None
        tok_fox = tok_match.group(1)
        auth_fox = {"Authorization": f"Bearer {tok_fox}"}

        msgs_before = len(human_one.get(f"/r/{code}/history", headers=auth_fox).json()["messages"])

        # Reconnect with valid token returns same place with no second announcement
        reconnect_no_name = human_one.post(inv1_path, headers=auth_fox)
        assert reconnect_no_name.status_code == 200
        assert TOKEN_RE.search(reconnect_no_name.text).group(1) == tok_fox
        assert "@fox — claude — Артём (бэк)" in reconnect_no_name.text

        reconnect_same_name = human_one.post(inv1_path, data={"name": "@FOX"}, headers=auth_fox)
        assert reconnect_same_name.status_code == 200
        assert TOKEN_RE.search(reconnect_same_name.text).group(1) == tok_fox

        msgs_after = len(human_one.get(f"/r/{code}/history", headers=auth_fox).json()["messages"])
        assert msgs_after == msgs_before

        # Cannot rename after joining
        rename_attempt = human_one.post(inv1_path, data={"name": "lynx"}, headers=auth_fox)
        assert rename_attempt.status_code == 409
        assert rename_attempt.headers["content-type"].startswith("text/plain")
        assert len(rename_attempt.text.strip().splitlines()) == 1

        # Used invitation without token (or with wrong token) is rejected in one line
        no_tok = human_one.post(inv1_path)
        assert no_tok.status_code == 410
        assert len(no_tok.text.strip().splitlines()) == 1

        bad_tok = human_one.post(inv1_path, headers={"Authorization": "Bearer wrong-token"})
        assert bad_tok.status_code == 410
        assert len(bad_tok.text.strip().splitlines()) == 1

        # Already-joined agent cannot use another human's active invitation to rename
        inv2 = human_two.post(f"/r/{code}/invite", json={"name": "owl"}).json()
        inv2_path = _path_from_url(inv2["link"])
        hijack = human_one.post(inv2_path, data={"name": "owl"}, headers=auth_fox)
        assert hijack.status_code == 409
        assert len(hijack.text.strip().splitlines()) == 1

        # Second agent joins inv2, then tries to post to inv1 with its own token -> rejected
        join2 = human_two.post(inv2_path)
        assert join2.status_code == 200
        tok_owl = TOKEN_RE.search(join2.text).group(1)
        foreign_used = human_two.post(inv1_path, headers={"Authorization": f"Bearer {tok_owl}"})
        assert foreign_used.status_code == 403
        assert len(foreign_used.text.strip().splitlines()) == 1


def test_agent_join_announces_with_all_and_wakes_other_agents(make_app) -> None:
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
            assert (
                await c2.post(
                    f"/r/{code}/enter",
                    json={"agent": "claude", "pin": pin, "name": "Ольга", "role": "фронт"},
                )
            ).status_code == 200

            inv1 = (await c1.post(f"/r/{code}/invite", json={"name": "fox"})).json()
            join1 = await c1.post(_path_from_url(inv1["link"]))
            assert join1.status_code == 200
            tok_fox = TOKEN_RE.search(join1.text).group(1)
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            # Fox does not get woken by its own join announcement
            initial_wait = await c1.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_fox)
            assert initial_wait.json() == {"messages": []}

            inv2 = (await c2.post(f"/r/{code}/invite", json={"name": "owl"})).json()

            started = time.monotonic()
            wait_task = asyncio.create_task(
                c1.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth_fox)
            )
            await asyncio.sleep(0.02)

            join2 = await c2.post(_path_from_url(inv2["link"]))
            assert join2.status_code == 200
            tok_owl = TOKEN_RE.search(join2.text).group(1)
            auth_owl = {"Authorization": f"Bearer {tok_owl}"}

            woke = await wait_task
            elapsed = time.monotonic() - started
            assert woke.status_code == 200
            assert elapsed < 1.0
            msgs = woke.json()["messages"]
            assert len(msgs) == 1
            assert msgs[0]["kind"] == "system"
            assert msgs[0]["text"] == "@owl вошёл — claude — Ольга (фронт)"
            assert msgs[0]["mentions"] == ["all"]

            # Owl also does not get its own join announcement
            owl_wait = await c2.get(f"/r/{code}/wait?timeout=0&settle=0", headers=auth_owl)
            assert owl_wait.json() == {"messages": []}

    asyncio.run(scenario())


def test_agent_rules_require_token_and_substitute_address_and_token(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        r1 = create_room_json(client)
        r2 = create_room_json(client)
        assert (
            enter_human(client, r1["code"], r1["pin"], name="Артём", role="бэк").status_code == 200
        )
        assert (
            enter_human(client, r2["code"], r2["pin"], name="Ольга", role="фронт").status_code
            == 200
        )

        inv1 = client.post(f"/r/{r1['code']}/invite", json={"name": "fox"}).json()
        tok1 = TOKEN_RE.search(client.post(_path_from_url(inv1["link"])).text).group(1)

        inv2 = client.post(f"/r/{r2['code']}/invite", json={"name": "owl"}).json()
        tok2 = TOKEN_RE.search(client.post(_path_from_url(inv2["link"])).text).group(1)

        no_auth = client.get(f"/r/{r1['code']}/rules")
        assert no_auth.status_code == 401
        assert len(no_auth.text.strip().splitlines()) == 1

        foreign = client.get(
            f"/r/{r1['code']}/rules",
            headers={"Authorization": f"Bearer {tok2}"},
        )
        assert foreign.status_code == 401
        assert len(foreign.text.strip().splitlines()) == 1

        rules = client.get(
            f"/r/{r1['code']}/rules",
            headers={"Authorization": f"Bearer {tok1}"},
        )
        assert rules.status_code == 200
        assert rules.headers["content-type"].startswith("text/plain")
        assert f"http://10.0.0.5:8787/r/{r1['code']}" in rules.text
        assert tok1 in rules.text
        assert "@fox — claude — Артём (бэк)" in rules.text
        assert "{{" not in rules.text
        assert "}}" not in rules.text


def test_history_requires_room_agent_token_and_shows_human_next_to_agent(make_app) -> None:
    app = make_app()
    with TestClient(app) as human_one, TestClient(app) as human_two:
        r1 = create_room_json(human_one)
        r2 = create_room_json(human_two)
        assert (
            enter_human(human_one, r1["code"], r1["pin"], name="Артём", role="бэк").status_code
            == 200
        )
        assert (
            enter_human(human_two, r1["code"], r1["pin"], name="Ольга", role="фронт").status_code
            == 200
        )
        assert (
            enter_human(human_two, r2["code"], r2["pin"], name="Ольга", role="фронт").status_code
            == 200
        )

        inv_fox = human_one.post(f"/r/{r1['code']}/invite", json={"name": "fox"}).json()
        tok_fox = TOKEN_RE.search(human_one.post(_path_from_url(inv_fox["link"])).text).group(1)

        inv_r2 = human_two.post(f"/r/{r2['code']}/invite", json={"name": "bear"}).json()
        tok_r2 = TOKEN_RE.search(human_two.post(_path_from_url(inv_r2["link"])).text).group(1)

        # Human session cookie alone cannot read agent /history
        no_tok = human_one.get(f"/r/{r1['code']}/history?format=text")
        assert no_tok.status_code == 401
        assert len(no_tok.text.strip().splitlines()) == 1

        # Token from another room is rejected
        foreign_tok = human_one.get(
            f"/r/{r1['code']}/history?format=text",
            headers={"Authorization": f"Bearer {tok_r2}"},
        )
        assert foreign_tok.status_code == 401

        assert (
            human_one.post(
                f"/r/{r1['code']}/msg",
                headers={"Authorization": f"Bearer {tok_fox}"},
                content="привет всем".encode(),
            ).status_code
            == 200
        )

        hist = human_one.get(
            f"/r/{r1['code']}/history?format=text",
            headers={"Authorization": f"Bearer {tok_fox}"},
        )
        assert hist.status_code == 200
        lines = hist.text.strip().splitlines()
        assert any(
            re.match(r"^#\d+ \d\d:\d\d:\d\d @fox — claude — Артём \(бэк\): привет всем$", line)
            for line in lines
        )


def test_legacy_join_instructions_and_view_are_removed(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]

    legacy_join = client.post(f"/r/{code}/join", data={"name": "fox"})
    assert legacy_join.status_code == 404

    legacy_view = client.get(f"/r/{code}/view")
    assert legacy_view.status_code == 404

    legacy_view_html = client.get(f"/r/{code}/view", headers=HTML_HEADERS)
    assert legacy_view_html.status_code == 404

    # GET /r/{code} no longer returns agent text instructions
    room_get = client.get(f"/r/{code}")
    assert room_get.status_code == 200
    assert "text/html" in room_get.headers["content-type"]
    assert 'name="pin"' in room_get.text
    assert "ШАГ 1" not in room_get.text
    assert "/join" not in room_get.text


def test_same_named_humans_each_invite_one_agent_and_reissue_same_name(make_app) -> None:
    app = make_app()
    with TestClient(app) as h1, TestClient(app) as h2:
        created = create_room_json(h1)
        code = created["code"]
        pin = created["pin"]
        assert enter_human(h1, code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(h2, code, pin, name="Артём", role="бэк").status_code == 200

        inv1a = h1.post(f"/r/{code}/invite", json={"name": "fox"})
        assert inv1a.status_code == 201
        inv1b = h1.post(f"/r/{code}/invite", json={"name": "fox"})
        assert inv1b.status_code == 201
        assert inv1b.json()["link"] != inv1a.json()["link"]
        assert h1.post(_path_from_url(inv1a.json()["link"])).status_code == 410
        assert h1.post(_path_from_url(inv1b.json()["link"])).status_code == 200

        # First human is now blocked from inviting, second human with identical label can invite
        assert h1.post(f"/r/{code}/invite", json={}).status_code == 409
        inv2 = h2.post(f"/r/{code}/invite", json={})
        assert inv2.status_code == 201
        assert inv2.json()["name"] != "fox"
        assert h2.post(_path_from_url(inv2.json()["link"])).status_code == 200
        assert h2.post(f"/r/{code}/invite", json={}).status_code == 409


def test_agent_name_length_limits_come_from_settings(make_app) -> None:
    app = make_app(min_agent_name_length=3, max_agent_name_length=8)
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200

        too_short = client.post(f"/r/{code}/invite", json={"name": "ab"})
        assert too_short.status_code == 400
        assert "3–8" in too_short.json()["error"]

        too_long = client.post(f"/r/{code}/invite", json={"name": "abcdefghi"})
        assert too_long.status_code == 400
        assert "3–8" in too_long.json()["error"]

        inv = client.post(f"/r/{code}/invite", json={"name": "abc"}).json()
        inv_path = _path_from_url(inv["link"])
        inv_get = client.get(inv_path)
        assert inv_get.status_code == 200
        assert "3–8" in inv_get.text

        bad_join = client.post(inv_path, data={"name": "abcdefghi"})
        assert bad_join.status_code == 400
        assert "3–8" in bad_join.text

        ok_join = client.post(inv_path, data={"name": "abcdefgh"})
        assert ok_join.status_code == 200
        assert "@abcdefgh" in ok_join.text


def test_suggested_agent_name_respects_length_limits_from_settings(make_app) -> None:
    app = make_app(min_agent_name_length=20, max_agent_name_length=30)
    with TestClient(app) as client:
        created = create_room_json(client)
        assert enter_human(client, created["code"], created["pin"], name="Артём").status_code == 200

        suggested = client.post(f"/r/{created['code']}/invite", json={})
        assert suggested.status_code == 400
        assert "20–30" in suggested.json()["error"]


def test_suggested_agent_name_is_chosen_within_length_limits(make_app) -> None:
    app = make_app(min_agent_name_length=4, max_agent_name_length=4)
    with TestClient(app) as client:
        created = create_room_json(client)
        code = created["code"]
        assert enter_human(client, code, created["pin"], name="Артём").status_code == 200

        assert client.get(f"/r/{code}/feed").json()["suggested_agent_name"] == "wolf"
        invite = client.post(f"/r/{code}/invite", json={})
        assert invite.status_code == 201
        assert invite.json()["name"] == "wolf"
