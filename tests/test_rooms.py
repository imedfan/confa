import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import (
    create_room_json,
    enter_human,
    invite_path_from_url,
    issue_invite,
    join_via_invite,
)

HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml"}


def test_home_page_has_create_button_without_legacy_fields(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Создать комнату" in resp.text
    assert 'name="title"' not in resp.text
    assert 'name="goal"' not in resp.text
    assert 'name="budget"' not in resp.text
    assert "/static/home.css" in resp.text
    assert "/static/home.js" in resp.text

    css = client.get("/static/home.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]

    js = client.get("/static/home.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]


def test_every_page_loads_theme_script_in_head_and_offers_theme_switch(
    client: TestClient,
) -> None:
    room = create_room_json(client)
    pages = {
        "главная": client.get("/"),
        "вход": client.get(f"/r/{room['code']}"),
        "комнаты нет": client.get("/r/missing0000"),
    }
    assert enter_human(client, room["code"], room["pin"]).status_code == 200
    pages["чат"] = client.get(f"/r/{room['code']}")
    assert "/static/view.js" in pages["чат"].text

    for title, page in pages.items():
        head = page.text.split("</head>")[0]
        assert '<script src="/static/theme.js"></script>' in head, title
        assert "data-theme-switch" in page.text, title
        assert "/static/logo-small-light.svg" in page.text, title

    theme_js = client.get("/static/theme.js")
    assert theme_js.status_code == 200
    assert "javascript" in theme_js.headers["content-type"]
    for light_asset in ("logo-light.svg", "logo-small-light.svg", "slogan-light.svg"):
        assert client.get(f"/static/{light_asset}").status_code == 200
    icons = client.get("/static/icons.svg").text
    for icon_id in ("sun", "moon", "monitor"):
        assert f'<symbol id="{icon_id}"' in icons


def test_create_room_returns_code_link_and_pin_without_title_goal_budget(
    client: TestClient,
) -> None:
    resp = client.post("/rooms", json={})
    assert resp.status_code == 201
    data = resp.json()
    assert set(data.keys()) == {"code", "link", "pin"}
    assert data["code"]
    assert data["link"] == f"http://testserver/r/{data['code']}"
    assert re.fullmatch(r"\d{4}", data["pin"])

    legacy_payload_resp = client.post(
        "/rooms",
        json={"title": "Лишнее", "goal": "Цель", "budget": 5},
    )
    assert legacy_payload_resp.status_code == 201
    legacy_data = legacy_payload_resp.json()
    assert set(legacy_data.keys()) == {"code", "link", "pin"}
    assert re.fullmatch(r"\d{4}", legacy_data["pin"])

    empty_body_resp = client.post("/rooms")
    assert empty_body_resp.status_code == 201
    assert set(empty_body_resp.json().keys()) == {"code", "link", "pin"}


def test_public_url_override(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787/")
    with TestClient(app) as c:
        created = create_room_json(c)
        code = created["code"]
        assert created["link"] == f"http://10.0.0.5:8787/r/{code}"
        assert enter_human(c, code, created["pin"], name="Артём", role="бэк").status_code == 200

        inv = issue_invite(c, code, name="fox")
        assert inv["link"].startswith(f"http://10.0.0.5:8787/r/{code}/invite/")
        assert inv["link"] in inv["prompt"]

        inv_get = c.get(invite_path_from_url(inv["link"]))
        assert inv_get.status_code == 200
        assert f'POST "{inv["link"]}"' in inv_get.text

        status, body, token = join_via_invite(c, inv["link"])
        assert status == 200
        assert token is not None
        assert f'"http://10.0.0.5:8787/r/{code}/rules"' in body

        auth = {"Authorization": f"Bearer {token}"}
        rules = c.get(f"/r/{code}/rules", headers=auth)
        assert rules.status_code == 200
        assert f'"http://10.0.0.5:8787/r/{code}/rules/listener"' in rules.text
        listener = c.get(f"/r/{code}/rules/listener", headers=auth)
        assert f"ws://10.0.0.5:8787/r/{code}/agent/ws?token={token}" in listener.text


def test_room_url_serves_html_and_legacy_endpoints_are_gone(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]

    page_plain = client.get(f"/r/{code}")
    assert page_plain.status_code == 200
    assert "text/html" in page_plain.headers["content-type"]
    assert page_plain.headers["cache-control"] == "no-store"
    assert 'name="pin"' in page_plain.text
    assert "ШАГ 1" not in page_plain.text
    assert "/join" not in page_plain.text

    assert client.get(f"/r/{code}/view").status_code == 404
    assert client.get(f"/r/{code}/view", headers=HTML_HEADERS).status_code == 404
    assert client.post(f"/r/{code}/join", data={"name": "fox"}).status_code == 404


def test_unknown_room_in_browser_and_api_returns_404(client: TestClient) -> None:
    missing_page = client.get("/r/no-such-room")
    assert missing_page.status_code == 404
    assert "text/html" in missing_page.headers["content-type"]
    assert "Комнаты нет" in missing_page.text
    assert "Создать новую" in missing_page.text
    assert 'href="/"' in missing_page.text

    missing_browser = client.get("/r/no-such-room", headers=HTML_HEADERS)
    assert missing_browser.status_code == 404
    assert "text/html" in missing_browser.headers["content-type"]
    assert "Комнаты нет" in missing_browser.text

    missing_invite = client.get("/r/no-such-room/invite/abc")
    assert missing_invite.status_code == 404
    assert missing_invite.headers["content-type"].startswith("text/plain")
    assert missing_invite.text == "Комнаты нет.\n"

    missing_rules = client.get("/r/no-such-room/rules")
    assert missing_rules.status_code == 404
    assert missing_rules.text == "Комнаты нет.\n"

    missing_view = client.get("/r/no-such-room/view")
    assert missing_view.status_code == 404
    assert missing_view.headers["content-type"].startswith("text/plain")
    assert missing_view.text == "Маршрут не найден.\n"

    unknown_path = client.get("/unknown")
    assert unknown_path.status_code == 404
    assert unknown_path.headers["content-type"].startswith("text/plain")
    assert unknown_path.text == "Маршрут не найден.\n"


def test_wrong_method_returns_russian_405_with_allow_header(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]

    resp = client.get(f"/r/{code}/msg")
    assert resp.status_code == 405
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "Метод не поддерживается.\n"
    assert "POST" in resp.headers.get("allow", "")

    rooms_get = client.get("/rooms")
    assert rooms_get.status_code == 405
    assert rooms_get.text == "Метод не поддерживается.\n"
    assert "POST" in rooms_get.headers.get("allow", "")


def test_restart_does_not_restore_room_from_journal(make_app, tmp_path: Path) -> None:
    data_dir = str(tmp_path / "persist")
    app1 = make_app(data_dir=data_dir)
    with TestClient(app1) as c1:
        created = create_room_json(c1)
        room_code = created["code"]
        assert (
            enter_human(c1, room_code, created["pin"], name="Артём", role="бэк").status_code == 200
        )
        inv = issue_invite(c1, room_code, name="fox")
        invite_secret = inv["link"].rsplit("/", 1)[-1]

    raw_log = (tmp_path / "persist" / f"{room_code}.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in raw_log.splitlines() if line.strip()]
    assert events
    assert all("pin" not in ev for ev in events)
    assert invite_secret not in raw_log

    app2 = make_app(data_dir=data_dir)
    with TestClient(app2) as c2:
        page = c2.get(f"/r/{room_code}")
        assert page.status_code == 404
        assert "text/html" in page.headers["content-type"]
        assert "Комнаты нет" in page.text
