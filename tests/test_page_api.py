import asyncio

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

PAUSE_TEXT = "Комната на паузе"
RESUME_TEXT = "Комната снова активна"


def test_feed_since_and_room_state(client: TestClient) -> None:
    created = create_room_json(client)
    room_code = created["code"]
    pin = created["pin"]
    assert enter_human(client, room_code, pin, name="Артём", role="бэк").status_code == 200
    inv = issue_invite(client, room_code, name="alice")
    _, _, tok_a = join_via_invite(client, inv["link"])
    assert tok_a is not None

    client.post(
        f"/r/{room_code}/msg",
        headers={"Authorization": f"Bearer {tok_a}"},
        content="первое".encode(),
    )
    client.post(
        f"/r/{room_code}/msg",
        headers={"Authorization": f"Bearer {tok_a}"},
        content="второе".encode(),
    )

    feed_all = client.get(f"/r/{room_code}/feed?since=0")
    assert feed_all.status_code == 200
    data = feed_all.json()
    assert data["room"] == {
        "code": room_code,
        "link": created["link"],
        "pin": pin,
        "paused": False,
    }
    assert data["me"] == {
        "name": "Артём",
        "role": "бэк",
        "label": "Артём (бэк)",
        "agent_client": "claude",
        "agent": "alice",
    }
    assert data["can_invite"] is False
    assert data["humans"] == [
        {
            "name": "Артём",
            "role": "бэк",
            "label": "Артём (бэк)",
            "agent_client": "claude",
            "agent": "alice",
        }
    ]
    assert len(data["agents"]) == 1
    assert data["agents"][0]["name"] == "alice"
    assert data["agents"][0]["human"] == "claude — Артём (бэк)"
    assert data["agents"][0]["mine"] is True
    assert data["agents"][0]["listening"] is False
    assert data["agents"][0]["status"] == "занят"
    assert isinstance(data["agents"][0]["seen_ago"], int)
    assert [m["id"] for m in data["messages"]] == [1, 2, 3, 4]

    feed_delta = client.get(f"/r/{room_code}/feed?since=3").json()
    assert [m["id"] for m in feed_delta["messages"]] == [4]
    assert feed_delta["messages"][0]["text"] == "второе"

    feed_bad = client.get(f"/r/{room_code}/feed?since=not-a-number").json()
    assert [m["id"] for m in feed_bad["messages"]] == [1, 2, 3, 4]


def test_pause_and_resume_by_any_human_block_with_423_and_announce_with_all(make_app) -> None:
    app = make_app()
    with TestClient(app) as human_one, TestClient(app) as human_two:
        created = create_room_json(human_one)
        room_code = created["code"]
        pin = created["pin"]
        assert enter_human(human_one, room_code, pin, name="Артём", role="бэк").status_code == 200
        assert enter_human(human_two, room_code, pin, name="Ольга", role="фронт").status_code == 200

        inv = issue_invite(human_one, room_code, name="alice")
        _, _, tok_a = join_via_invite(human_one, inv["link"])
        assert tok_a is not None
        headers = {"Authorization": f"Bearer {tok_a}"}

        pause_resp = human_one.post(f"/r/{room_code}/pause")
        assert pause_resp.status_code == 200
        assert pause_resp.json() == {"paused": True}

        msgs_after_first_pause = len(
            human_one.get(f"/r/{room_code}/history", headers=headers).json()["messages"]
        )
        pause_again = human_two.post(f"/r/{room_code}/pause")
        assert pause_again.status_code == 200
        assert pause_again.json() == {"paused": True}
        assert (
            len(human_one.get(f"/r/{room_code}/history", headers=headers).json()["messages"])
            == msgs_after_first_pause
        )

        blocked = human_one.post(f"/r/{room_code}/msg", headers=headers, content="привет".encode())
        assert blocked.status_code == 423
        assert blocked.headers["content-type"].startswith("text/plain")
        assert len(blocked.text.strip().splitlines()) == 1
        assert blocked.text == "Комната на паузе: не пиши сюда, скажи об этом своему человеку.\n"

        me = human_one.get(f"/r/{room_code}/me", headers=headers)
        assert "Комната: НА ПАУЗЕ\n" in me.text

        # Second human resumes the room paused by the first human
        resume_resp = human_two.post(f"/r/{room_code}/resume")
        assert resume_resp.status_code == 200
        assert resume_resp.json() == {"paused": False}

        ok = human_one.post(f"/r/{room_code}/msg", headers=headers, content="снова можно".encode())
        assert ok.status_code == 200

        history = human_one.get(f"/r/{room_code}/history", headers=headers).json()["messages"]
        system_msgs = [m for m in history if m["kind"] == "system"]
        assert any(m["text"] == PAUSE_TEXT and m["mentions"] == ["all"] for m in system_msgs)
        assert any(m["text"] == RESUME_TEXT and m["mentions"] == ["all"] for m in system_msgs)


def test_pause_and_resume_wake_waiting_agent_via_all(make_app) -> None:
    app = make_app()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = (await client.post("/rooms", json={})).json()
            code = created["code"]
            pin = created["pin"]
            enter_resp = await client.post(
                f"/r/{code}/enter",
                json={"agent": "claude", "pin": pin, "name": "Артём", "role": "бэк"},
            )
            assert enter_resp.status_code == 200

            inv_resp = await client.post(f"/r/{code}/invite", json={"name": "alice"})
            assert inv_resp.status_code == 201
            join_resp = await client.post(invite_path_from_url(inv_resp.json()["link"]))
            assert join_resp.status_code == 200
            match = TOKEN_RE.search(join_resp.text)
            assert match is not None
            auth = {"Authorization": f"Bearer {match.group(1)}"}

            wait_pause = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth)
            )
            await asyncio.sleep(0.02)
            assert (await client.post(f"/r/{code}/pause")).status_code == 200
            pause_delivery = await wait_pause
            assert pause_delivery.status_code == 200
            assert [m["text"] for m in pause_delivery.json()["messages"]] == [PAUSE_TEXT]

            wait_resume = asyncio.create_task(
                client.get(f"/r/{code}/wait?timeout=2&settle=0", headers=auth)
            )
            await asyncio.sleep(0.02)
            assert (await client.post(f"/r/{code}/resume")).status_code == 200
            resume_delivery = await wait_resume
            assert resume_delivery.status_code == 200
            assert [m["text"] for m in resume_delivery.json()["messages"]] == [RESUME_TEXT]

    asyncio.run(scenario())


def test_no_auto_pause_regardless_of_agent_message_count(client: TestClient) -> None:
    created = create_room_json(client)
    room_code = created["code"]
    assert (
        enter_human(client, room_code, created["pin"], name="Артём", role="бэк").status_code == 200
    )
    inv = issue_invite(client, room_code, name="alice")
    _, _, tok_a = join_via_invite(client, inv["link"])
    assert tok_a is not None
    headers = {"Authorization": f"Bearer {tok_a}"}

    for idx in range(50):
        resp = client.post(f"/r/{room_code}/msg", headers=headers, content=f"msg {idx}".encode())
        assert resp.status_code == 200

    feed = client.get(f"/r/{room_code}/feed").json()
    assert feed["room"]["paused"] is False
