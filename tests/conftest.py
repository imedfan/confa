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


def invite_path_from_url(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", url)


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
    agent: str = "claude",
):
    return client.post(
        f"/r/{code}/enter",
        json={"pin": pin, "name": name, "role": role, "agent": agent},
    )


def issue_invite(client: TestClient, code: str, name: str = "") -> dict:
    payload = {"name": name} if name else {}
    resp = client.post(f"/r/{code}/invite", json=payload)
    assert resp.status_code == 201
    return resp.json()


def join_via_invite(
    client: TestClient,
    invite_link: str,
    name: str | None = None,
    token: str | None = None,
) -> tuple[int, str, str | None]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    path = invite_path_from_url(invite_link)
    if name is None:
        resp = client.post(path, headers=headers)
    else:
        resp = client.post(path, data={"name": name}, headers=headers)
    match = TOKEN_RE.search(resp.text)
    extracted = match.group(1) if match else None
    return resp.status_code, resp.text, extracted


def invite_and_join_agent(
    client: TestClient,
    code: str,
    pin: str,
    name: str = "",
    human_name: str = "Артём",
    human_role: str = "бэк",
    agent: str = "claude",
) -> tuple[int, str, str | None]:
    with TestClient(client.app) as helper:
        enter_resp = enter_human(helper, code, pin, name=human_name, role=human_role, agent=agent)
        assert enter_resp.status_code == 200
        inv = issue_invite(helper, code, name=name)
        return join_via_invite(helper, inv["link"])
