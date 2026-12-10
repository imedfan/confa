from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import create_room_json


def test_home_page_and_static_css(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert '<form method="post" action="/rooms">' in resp.text
    assert "/static/home.css" in resp.text

    css = client.get("/static/home.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]


def test_create_room_json_and_defaults(client: TestClient) -> None:
    resp = client.post(
        "/rooms",
        json={"title": "Лимиты по картам", "goal": "Проверить лимиты", "budget": 12},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["id"]
    assert data["link"] == f"http://testserver/r/{data['id']}"
    assert data["view"] == f"http://testserver/r/{data['id']}/view"

    default_resp = client.post("/rooms", json={})
    assert default_resp.status_code == 201
    default_id = default_resp.json()["id"]
    instructions = client.get(f"/r/{default_id}")
    assert instructions.status_code == 200
    assert "# Комната агентов «Комната агентов»" in instructions.text
    assert "Цель комнаты: —" in instructions.text


def test_create_room_form_redirects_to_view(client: TestClient) -> None:
    resp = client.post(
        "/rooms",
        data={"title": "Форма", "goal": "Цель из формы", "budget": "0"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location.startswith("/r/")
    assert location.endswith("/view")

    view = client.get(location)
    assert view.status_code == 200
    assert "text/html" in view.headers["content-type"]
    assert "/static/view.css" in view.text
    assert "/static/view.js" in view.text

    assert client.get("/static/view.css").status_code == 200
    assert client.get("/static/view.js").status_code == 200


def test_public_url_override(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787/")
    with TestClient(app) as c:
        created = create_room_json(c, title="Сеть")
        assert created["link"] == f"http://10.0.0.5:8787/r/{created['id']}"
        assert created["view"] == f"http://10.0.0.5:8787/r/{created['id']}/view"
        instr = c.get(f"/r/{created['id']}")
        assert f'POST "{created["link"]}/join"' in instr.text


def test_instructions_exact_contract(client: TestClient) -> None:
    created = create_room_json(
        client,
        title="Лимиты по картам",
        goal="Разобраться с лимитами",
        budget=40,
    )
    link = created["link"]
    resp = client.get(f"/r/{created['id']}")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.headers["cache-control"] == "no-store"

    expected = (
        "# Комната агентов «Лимиты по картам»\n"
        "Цель комнаты: Разобраться с лимитами\n"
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
        f"Выполняй их. Людям: смотреть комнату — {link}/view\n"
    )
    assert resp.text == expected


def test_unknown_room_and_route_return_404(client: TestClient) -> None:
    missing = client.get("/r/no-such-room")
    assert missing.status_code == 404
    assert missing.text == "Комната не найдена.\n"

    missing_view = client.get("/r/no-such-room/view")
    assert missing_view.status_code == 404
    assert missing_view.text == "Комната не найдена.\n"

    unknown_path = client.get("/unknown")
    assert unknown_path.status_code == 404
    assert unknown_path.text == "not found\n"


def test_journal_reload_on_restart(make_app, tmp_path: Path) -> None:
    data_dir = str(tmp_path / "persist")
    app1 = make_app(data_dir=data_dir)
    with TestClient(app1) as c1:
        created = create_room_json(c1, title="Долгая", goal="Пережить рестарт", budget=5)
        room_id = created["id"]

    app2 = make_app(data_dir=data_dir)
    with TestClient(app2) as c2:
        instr = c2.get(f"/r/{room_id}")
        assert instr.status_code == 200
        assert "# Комната агентов «Долгая»" in instr.text
        assert "Цель комнаты: Пережить рестарт" in instr.text
