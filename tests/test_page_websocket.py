from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import (
    create_room_json,
    enter_human,
    issue_invite,
    join_via_invite,
)

STATIC_VIEW_JS = Path(__file__).resolve().parent.parent / "agent_room" / "static" / "view.js"


def _enter_and_get_session(
    client: TestClient,
    code: str,
    pin: str,
    name: str,
    role: str,
) -> str:
    resp = enter_human(client, code, pin, name=name, role=role)
    assert resp.status_code == 200
    session_id = resp.cookies.get("room_session")
    assert session_id
    return session_id


def _receive_event_types(ws, count: int) -> list[dict]:
    return [ws.receive_json() for _ in range(count)]


def test_page_websocket_snapshot_contains_full_room_state(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]

    # Enter first human; cookie from Set-Cookie (Path=/r/{code}) must work for /r/{code}/ws
    artem_session = _enter_and_get_session(client, code, pin, name="Артём", role="бэк")
    inv_fox = issue_invite(client, code, name="fox")
    _, _, tok_fox = join_via_invite(client, inv_fox["link"])
    assert tok_fox is not None

    # Second human enters via separate request without disturbing artem's cookie jar
    client.cookies.clear()
    olga_session = _enter_and_get_session(client, code, pin, name="Ольга", role="фронт")
    client.cookies.clear()

    # Agent posts a message and room is paused before socket connects
    post_resp = client.post(
        f"/r/{code}/msg",
        headers={"Authorization": f"Bearer {tok_fox}"},
        content="привет комнате".encode(),
    )
    assert post_resp.status_code == 200
    pause_resp = client.post(
        f"/r/{code}/pause",
        headers={"cookie": f"room_session={artem_session}"},
    )
    assert pause_resp.status_code == 200

    # Restore artem's cookie via the cookie jar to verify Set-Cookie path compatibility
    client.cookies.set("room_session", artem_session, path=f"/r/{code}")
    with client.websocket_connect(f"/r/{code}/ws") as ws:
        snap = ws.receive_json()

    assert snap["type"] == "snapshot"
    assert snap["room"] == {
        "code": code,
        "link": created["link"],
        "pin": pin,
        "paused": True,
    }
    assert snap["me"] == {
        "name": "Артём",
        "role": "бэк",
        "label": "Артём (бэк)",
        "agent_client": "claude",
        "agent": "fox",
    }
    assert snap["can_invite"] is False
    assert isinstance(snap["suggested_agent_name"], str) and snap["suggested_agent_name"]
    assert snap["humans"] == [
        {
            "name": "Артём",
            "role": "бэк",
            "label": "Артём (бэк)",
            "agent_client": "claude",
            "agent": "fox",
        },
        {
            "name": "Ольга",
            "role": "фронт",
            "label": "Ольга (фронт)",
            "agent_client": "claude",
            "agent": None,
        },
    ]
    assert snap["agents"] == [
        {
            "name": "fox",
            "human": "claude — Артём (бэк)",
            "mine": True,
            "listening": False,
            "status": "занят",
        }
    ]
    assert [m["id"] for m in snap["messages"]] == [1, 2, 3, 4, 5]
    assert snap["messages"][0]["text"] == "Вошёл человек: Артём (бэк)"
    assert snap["messages"][1]["text"] == "@fox вошёл — claude — Артём (бэк)"
    assert snap["messages"][2]["text"] == "Вошёл человек: Ольга (фронт)"
    assert snap["messages"][3]["from"] == "fox"
    assert snap["messages"][3]["text"] == "привет комнате"
    assert "Комната на паузе" in snap["messages"][4]["text"]

    # Olga's snapshot reflects her perspective (mine=False, can_invite=True)
    client.cookies.clear()
    with client.websocket_connect(
        f"/r/{code}/ws",
        headers={"cookie": f"room_session={olga_session}"},
    ) as ws_olga:
        olga_snap = ws_olga.receive_json()

    assert olga_snap["type"] == "snapshot"
    assert olga_snap["me"] == {
        "name": "Ольга",
        "role": "фронт",
        "label": "Ольга (фронт)",
        "agent_client": "claude",
        "agent": None,
    }
    assert olga_snap["can_invite"] is True
    assert olga_snap["agents"][0]["mine"] is False


def test_page_websocket_rejects_missing_forged_foreign_session_and_unknown_room(
    client: TestClient,
) -> None:
    room1 = create_room_json(client)
    room2 = create_room_json(client)
    r1_session = _enter_and_get_session(client, room1["code"], room1["pin"], "Артём", "бэк")
    client.cookies.clear()

    # No session cookie
    with (
        client.websocket_connect(f"/r/{room1['code']}/ws") as ws,
        pytest.raises(WebSocketDisconnect) as exc_no_cookie,
    ):
        ws.receive_json()
    assert exc_no_cookie.value.code == 4401

    # Forged session cookie
    with (
        client.websocket_connect(
            f"/r/{room1['code']}/ws",
            headers={"cookie": "room_session=forged-session"},
        ) as ws,
        pytest.raises(WebSocketDisconnect) as exc_forged,
    ):
        ws.receive_json()
    assert exc_forged.value.code == 4401

    # Valid session cookie from room1 used on room2
    with (
        client.websocket_connect(
            f"/r/{room2['code']}/ws",
            headers={"cookie": f"room_session={r1_session}"},
        ) as ws,
        pytest.raises(WebSocketDisconnect) as exc_foreign,
    ):
        ws.receive_json()
    assert exc_foreign.value.code == 4401

    # Unknown room
    with (
        client.websocket_connect("/r/no-such-room/ws") as ws,
        pytest.raises(WebSocketDisconnect) as exc_missing,
    ):
        ws.receive_json()
    assert exc_missing.value.code == 4404


def test_page_websocket_broadcasts_all_room_events_to_all_open_sockets(
    client: TestClient,
) -> None:
    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]

    artem_session = _enter_and_get_session(client, code, pin, name="Артём", role="бэк")
    client.cookies.clear()

    with client.websocket_connect(
        f"/r/{code}/ws",
        headers={"cookie": f"room_session={artem_session}"},
    ) as ws_artem:
        snap_artem = ws_artem.receive_json()
        assert snap_artem["type"] == "snapshot"
        assert len(snap_artem["humans"]) == 1

        # 1) Second human enters -> artem's socket gets members + system message
        olga_session = _enter_and_get_session(client, code, pin, name="Ольга", role="фронт")
        client.cookies.clear()
        ev_enter = _receive_event_types(ws_artem, 2)
        by_type = {ev["type"]: ev for ev in ev_enter}
        assert set(by_type) == {"members", "message"}
        assert [h["label"] for h in by_type["members"]["humans"]] == [
            "Артём (бэк)",
            "Ольга (фронт)",
        ]
        assert by_type["message"]["message"]["text"] == "Вошёл человек: Ольга (фронт)"

        # Now Olga also connects her page socket
        with client.websocket_connect(
            f"/r/{code}/ws",
            headers={"cookie": f"room_session={olga_session}"},
        ) as ws_olga:
            snap_olga = ws_olga.receive_json()
            assert snap_olga["type"] == "snapshot"
            assert len(snap_olga["humans"]) == 2

            # 2) Agent joins -> both sockets get members + system message
            inv_resp = client.post(
                f"/r/{code}/invite",
                json={"name": "fox"},
                headers={"cookie": f"room_session={artem_session}"},
            )
            assert inv_resp.status_code == 201
            _, _, tok_fox = join_via_invite(client, inv_resp.json()["link"])
            assert tok_fox is not None
            auth_fox = {"Authorization": f"Bearer {tok_fox}"}

            artem_join = {ev["type"]: ev for ev in _receive_event_types(ws_artem, 2)}
            olga_join = {ev["type"]: ev for ev in _receive_event_types(ws_olga, 2)}
            assert set(artem_join) == {"members", "message"}
            assert set(olga_join) == {"members", "message"}
            assert artem_join["members"]["can_invite"] is False
            assert artem_join["members"]["me"]["agent"] == "fox"
            assert artem_join["members"]["agents"][0]["mine"] is True
            assert olga_join["members"]["can_invite"] is True
            assert olga_join["members"]["me"]["agent"] is None
            assert olga_join["members"]["agents"][0]["mine"] is False
            assert artem_join["message"]["message"]["text"] == "@fox вошёл — claude — Артём (бэк)"
            assert olga_join["message"]["message"]["text"] == "@fox вошёл — claude — Артём (бэк)"

            # 3) Agent posts message -> both sockets get message event
            msg_resp = client.post(
                f"/r/{code}/msg",
                headers=auth_fox,
                content="готово @all".encode(),
            )
            assert msg_resp.status_code == 200
            ev_msg_a = ws_artem.receive_json()
            ev_msg_o = ws_olga.receive_json()
            assert ev_msg_a["type"] == "message"
            assert ev_msg_a["message"]["from"] == "fox"
            assert ev_msg_a["message"]["text"] == "готово @all"
            assert ev_msg_o == ev_msg_a

            # 4) Agent status changes (busy -> listening -> busy via /wait) -> both sockets
            wait_resp = client.get(f"/r/{code}/wait?timeout=0.05&settle=0", headers=auth_fox)
            assert wait_resp.status_code == 200
            for ws in (ws_artem, ws_olga):
                ev_on = ws.receive_json()
                ev_off = ws.receive_json()
                assert ev_on == {
                    "type": "agent_status",
                    "agent": "fox",
                    "listening": True,
                    "status": "слушает",
                }
                assert ev_off == {
                    "type": "agent_status",
                    "agent": "fox",
                    "listening": False,
                    "status": "занят",
                }

            # 5) Pause -> both sockets get pause(True) + system message
            assert (
                client.post(
                    f"/r/{code}/pause",
                    headers={"cookie": f"room_session={olga_session}"},
                ).status_code
                == 200
            )
            for ws in (ws_artem, ws_olga):
                ev_pause = {ev["type"]: ev for ev in _receive_event_types(ws, 2)}
                assert ev_pause["pause"] == {"type": "pause", "paused": True}
                assert "Комната на паузе" in ev_pause["message"]["message"]["text"]

            # 6) Resume -> both sockets get pause(False) + system message
            assert (
                client.post(
                    f"/r/{code}/resume",
                    headers={"cookie": f"room_session={artem_session}"},
                ).status_code
                == 200
            )
            for ws in (ws_artem, ws_olga):
                ev_resume = {ev["type"]: ev for ev in _receive_event_types(ws, 2)}
                assert ev_resume["pause"] == {"type": "pause", "paused": False}
                assert "Комната снова активна" in ev_resume["message"]["message"]["text"]

            # 7) Disconnect agent -> both sockets get members + system message
            assert (
                client.post(
                    f"/r/{code}/agents/fox/disconnect",
                    headers={"cookie": f"room_session={olga_session}"},
                ).status_code
                == 200
            )
            artem_disc = {ev["type"]: ev for ev in _receive_event_types(ws_artem, 2)}
            olga_disc = {ev["type"]: ev for ev in _receive_event_types(ws_olga, 2)}
            assert artem_disc["members"]["agents"] == []
            assert artem_disc["members"]["can_invite"] is True
            assert artem_disc["members"]["me"]["agent"] is None
            assert olga_disc["members"]["agents"] == []
            assert artem_disc["message"]["message"]["text"] == "@fox отключён: Ольга (фронт)"
            assert olga_disc["message"]["message"]["text"] == "@fox отключён: Ольга (фронт)"


def test_multiple_tabs_of_same_session_receive_identical_events(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    pin = created["pin"]

    session = _enter_and_get_session(client, code, pin, name="Артём", role="бэк")
    inv = issue_invite(client, code, name="fox")
    _, _, tok_fox = join_via_invite(client, inv["link"])
    assert tok_fox is not None
    client.cookies.clear()

    cookie_hdr = {"cookie": f"room_session={session}"}
    with (
        client.websocket_connect(f"/r/{code}/ws", headers=cookie_hdr) as tab1,
        client.websocket_connect(f"/r/{code}/ws", headers=cookie_hdr) as tab2,
    ):
        snap1 = tab1.receive_json()
        snap2 = tab2.receive_json()
        assert snap1 == snap2

        assert (
            client.post(
                f"/r/{code}/msg",
                headers={"Authorization": f"Bearer {tok_fox}"},
                content="проверка двух вкладок".encode(),
            ).status_code
            == 200
        )
        assert tab1.receive_json() == tab2.receive_json()

        assert client.post(f"/r/{code}/pause", headers=cookie_hdr).status_code == 200
        assert _receive_event_types(tab1, 2) == _receive_event_types(tab2, 2)

        assert (
            client.post(
                f"/r/{code}/leave", headers={"Authorization": f"Bearer {tok_fox}"}
            ).status_code
            == 200
        )
        assert _receive_event_types(tab1, 2) == _receive_event_types(tab2, 2)

    # Closing one tab must not disrupt a still-open tab of the same session
    with client.websocket_connect(f"/r/{code}/ws", headers=cookie_hdr) as tab_stay:
        assert tab_stay.receive_json()["type"] == "snapshot"
        with client.websocket_connect(f"/r/{code}/ws", headers=cookie_hdr) as tab_close:
            assert tab_close.receive_json()["type"] == "snapshot"
        assert client.post(f"/r/{code}/resume", headers=cookie_hdr).status_code == 200
        evs = {ev["type"]: ev for ev in _receive_event_types(tab_stay, 2)}
        assert evs["pause"] == {"type": "pause", "paused": False}


def test_view_js_uses_websocket_and_has_no_feed_polling() -> None:
    source = STATIC_VIEW_JS.read_text(encoding="utf-8")
    assert "new WebSocket(" in source
    assert "/ws" in source
    assert "/feed" not in source
    assert "setInterval(" not in source
