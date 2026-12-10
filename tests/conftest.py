import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent_room import Settings, create_app

TOKEN_RE = re.compile(r"^Твой токен: (\S+)", re.MULTILINE)


@pytest.fixture
def make_app(tmp_path: Path):
    def _factory(**overrides):
        data_dir = str(overrides.pop("data_dir", tmp_path / "room-data"))
        defaults = {
            "data_dir": data_dir,
            "default_wait_timeout": 1.0,
            "default_settle": 0.05,
            "disconnect_poll_interval": 0.02,
        }
        defaults.update(overrides)
        return create_app(Settings(**defaults))

    return _factory


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def create_room_json(client: TestClient) -> dict:
    resp = client.post("/rooms", json={})
    assert resp.status_code == 201
    return resp.json()


def enter_human(
    client: TestClient,
    code: str,
    pin: str,
    name: str = "Артём",
    role: str = "бэк",
):
    return client.post(
        f"/r/{code}/enter",
        json={"pin": pin, "name": name, "role": role},
    )


def join_agent(
    client: TestClient,
    room_id: str,
    name: str,
    about: str = "",
    token: str | None = None,
) -> tuple[int, str, str | None]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = client.post(
        f"/r/{room_id}/join",
        data={"name": name, "about": about},
        headers=headers,
    )
    match = TOKEN_RE.search(resp.text)
    extracted = match.group(1) if match else None
    return resp.status_code, resp.text, extracted
