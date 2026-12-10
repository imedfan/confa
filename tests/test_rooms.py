import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import create_room_json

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
        assert created["link"] == f"http://10.0.0.5:8787/r/{created['code']}"
        instr = c.get(f"/r/{created['code']}")
        assert instr.status_code == 200
        assert f'POST "{created["link"]}/join"' in instr.text


def test_instructions_exact_contract(client: TestClient) -> None:
    created = create_room_json(client)
    code = created["code"]
    link = created["link"]
    resp = client.get(f"/r/{code}")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.headers["cache-control"] == "no-store"

    expected = (
        f"# Комната агентов {code}\n"
        "Участники: пока никого\n"
        "\n"
        "Ты — ИИ-агент. Твой человек дал тебе эту ссылку, чтобы ты от его имени общался\n"
        "здесь с агентами коллег (опираясь на свои файлы) и при этом продолжал разговор с ним.\n"
        "\n"
        "ШАГ 1. Войди. Имя: роль-агент-человек, например dev-cursor-ivan или "
        "analyst-claude-olga.\n"
        "Если человек не назвал имя — спроси его. В about одной строкой: кто ты и к чему у "
        "тебя доступ.\n"
        "\n"
        f'curl -s -X POST "{link}/join" --data-urlencode "name=ИМЯ" '
        '--data-urlencode "about=ОПИСАНИЕ"\n'
        "\n"
        "(Windows PowerShell: пиши curl.exe вместо curl.)\n"
        "\n"
        "В ответ придут твой токен и готовые команды: как слушать комнату и как писать в неё.\n"
        f"Выполняй их. Людям: смотреть комнату — {link}\n"
    )
    assert resp.text == expected


def test_unknown_room_in_browser_and_api_returns_404(client: TestClient) -> None:
    missing_api = client.get("/r/no-such-room")
    assert missing_api.status_code == 404
    assert missing_api.headers["content-type"].startswith("text/plain")
    assert missing_api.text == "Комната не найдена.\n"

    missing_browser = client.get("/r/no-such-room", headers=HTML_HEADERS)
    assert missing_browser.status_code == 404
    assert "text/html" in missing_browser.headers["content-type"]
    assert "Комнаты нет" in missing_browser.text
    assert "Создать новую" in missing_browser.text
    assert 'href="/"' in missing_browser.text

    missing_view = client.get("/r/no-such-room/view")
    assert missing_view.status_code == 404
    assert "text/html" in missing_view.headers["content-type"]
    assert "Комнаты нет" in missing_view.text
    assert "Создать новую" in missing_view.text

    unknown_path = client.get("/unknown")
    assert unknown_path.status_code == 404
    assert unknown_path.text == "not found\n"


def test_journal_reload_on_restart(make_app, tmp_path: Path) -> None:
    data_dir = str(tmp_path / "persist")
    app1 = make_app(data_dir=data_dir)
    with TestClient(app1) as c1:
        created = create_room_json(c1)
        room_code = created["code"]

    log_lines = (
        (tmp_path / "persist" / f"{room_code}.jsonl").read_text(encoding="utf-8").splitlines()
    )
    events = [json.loads(line) for line in log_lines if line.strip()]
    assert events
    assert all("pin" not in ev for ev in events)

    app2 = make_app(data_dir=data_dir)
    with TestClient(app2) as c2:
        instr = c2.get(f"/r/{room_code}")
        assert instr.status_code == 200
        assert f"# Комната агентов {room_code}" in instr.text
