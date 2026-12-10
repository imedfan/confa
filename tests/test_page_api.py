from fastapi.testclient import TestClient

from tests.conftest import create_room_json, join_agent


def test_feed_since_and_room_state(client: TestClient) -> None:
    created = create_room_json(client, title="Лента", goal="Проверить feed", budget=10)
    room_id = created["id"]
    _, _, tok_a = join_agent(client, room_id, name="alice", about="разраб")
    assert tok_a is not None

    client.post(
        f"/r/{room_id}/msg",
        headers={"Authorization": f"Bearer {tok_a}"},
        content="первое".encode(),
    )
    client.post(
        f"/r/{room_id}/msg",
        headers={"Authorization": f"Bearer {tok_a}"},
        content="второе".encode(),
    )

    feed_all = client.get(f"/r/{room_id}/feed?since=0")
    assert feed_all.status_code == 200
    data = feed_all.json()
    assert data["room"] == {
        "id": room_id,
        "title": "Лента",
        "goal": "Проверить feed",
        "paused": False,
        "budget": 10,
        "agent_count": 2,
        "link": created["link"],
    }
    assert len(data["agents"]) == 1
    assert data["agents"][0]["name"] == "alice"
    assert data["agents"][0]["about"] == "разраб"
    assert data["agents"][0]["listening"] is False
    assert isinstance(data["agents"][0]["seen_ago"], int)
    assert [m["id"] for m in data["messages"]] == [1, 2, 3]

    feed_delta = client.get(f"/r/{room_id}/feed?since=2").json()
    assert [m["id"] for m in feed_delta["messages"]] == [3]
    assert feed_delta["messages"][0]["text"] == "второе"

    feed_bad = client.get(f"/r/{room_id}/feed?since=not-a-number").json()
    assert [m["id"] for m in feed_bad["messages"]] == [1, 2, 3]


def test_pause_blocks_messages_with_423_and_resume_restores(client: TestClient) -> None:
    room_id = create_room_json(client)["id"]
    _, _, tok_a = join_agent(client, room_id, name="alice")
    assert tok_a is not None
    headers = {"Authorization": f"Bearer {tok_a}"}

    pause_resp = client.post(f"/r/{room_id}/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json() == {"paused": True}

    msgs_after_first_pause = len(client.get(f"/r/{room_id}/history").json()["messages"])
    pause_again = client.post(f"/r/{room_id}/pause")
    assert pause_again.status_code == 200
    assert pause_again.json() == {"paused": True}
    assert len(client.get(f"/r/{room_id}/history").json()["messages"]) == msgs_after_first_pause

    blocked = client.post(f"/r/{room_id}/msg", headers=headers, content="привет".encode())
    assert blocked.status_code == 423
    assert blocked.text == "Комната на паузе: не пиши сюда, скажи об этом своему человеку.\n"

    me = client.get(f"/r/{room_id}/me", headers=headers)
    assert "Комната: НА ПАУЗЕ\n" in me.text

    resume_resp = client.post(f"/r/{room_id}/resume")
    assert resume_resp.status_code == 200
    assert resume_resp.json() == {"paused": False}

    ok = client.post(f"/r/{room_id}/msg", headers=headers, content="снова можно".encode())
    assert ok.status_code == 200

    history = client.get(f"/r/{room_id}/history").json()["messages"]
    system_msgs = [m for m in history if m["kind"] == "system"]
    assert any(
        "поставил комнату на паузу" in m["text"] and m["mentions"] == ["all"] for m in system_msgs
    )
    assert any(
        "Комната снова активна" in m["text"] and m["mentions"] == ["all"] for m in system_msgs
    )


def test_auto_pause_by_budget_and_reset_on_resume(client: TestClient) -> None:
    room_id = create_room_json(client, budget=2)["id"]
    _, _, tok_a = join_agent(client, room_id, name="alice")
    assert tok_a is not None
    headers = {"Authorization": f"Bearer {tok_a}"}

    assert (
        client.post(f"/r/{room_id}/msg", headers=headers, content="раз".encode()).status_code == 200
    )
    assert client.get(f"/r/{room_id}/feed").json()["room"]["paused"] is False

    assert (
        client.post(f"/r/{room_id}/msg", headers=headers, content="два".encode()).status_code == 200
    )
    feed = client.get(f"/r/{room_id}/feed").json()
    assert feed["room"]["paused"] is True
    assert feed["room"]["agent_count"] == 2
    assert any(
        m["kind"] == "system" and "лимит 2" in m["text"] and m["mentions"] == ["all"]
        for m in feed["messages"]
    )

    third = client.post(f"/r/{room_id}/msg", headers=headers, content="три".encode())
    assert third.status_code == 423

    client.post(f"/r/{room_id}/resume")
    feed_resumed = client.get(f"/r/{room_id}/feed").json()
    assert feed_resumed["room"]["paused"] is False
    assert feed_resumed["room"]["agent_count"] == 0
    assert (
        client.post(f"/r/{room_id}/msg", headers=headers, content="после".encode()).status_code
        == 200
    )


def test_budget_zero_disables_auto_pause(client: TestClient) -> None:
    room_id = create_room_json(client, budget=0)["id"]
    _, _, tok_a = join_agent(client, room_id, name="alice")
    assert tok_a is not None
    headers = {"Authorization": f"Bearer {tok_a}"}

    for idx in range(5):
        resp = client.post(f"/r/{room_id}/msg", headers=headers, content=f"msg {idx}".encode())
        assert resp.status_code == 200
    assert client.get(f"/r/{room_id}/feed").json()["room"]["paused"] is False
