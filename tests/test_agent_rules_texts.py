import re

from fastapi.testclient import TestClient

from tests.conftest import (
    create_room_json,
    enter_human,
    invite_and_join_agent,
    invite_path_from_url,
    issue_invite,
    join_via_invite,
)

CURL_LINE_RE = re.compile(
    r'^(?:curl(?:\.exe)?)\s+-s\s+(?:-X\s+(POST)\s+)?-H\s+"Authorization:\s+Bearer\s+(\S+)"\s+"(https?://[^"]+)"'
)


def test_prompt_and_short_entry_flow_lead_to_agent_rules(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200

        inv = issue_invite(client, code, name="fox")
        prompt = inv["prompt"]
        invite_link = inv["link"]

        # Prompt is 2-3 lines, has curl -s <invite_link>, follow response, keep answering human
        prompt_lines = prompt.strip().splitlines()
        assert 2 <= len(prompt_lines) <= 3
        assert f'curl -s "{invite_link}"' in prompt
        assert "следуй ответу" in prompt.lower()
        assert "продолжай отвечать" in prompt.lower()
        assert "слушаешь комнату" in prompt.lower()
        assert "curl.exe" in prompt
        assert "{{" not in prompt
        assert "}}" not in prompt

        # GET invite response is short, has one next command (POST invite link)
        inv_resp = client.get(invite_path_from_url(invite_link))
        assert inv_resp.status_code == 200
        assert inv_resp.headers["content-type"].startswith("text/plain")
        assert len(inv_resp.text.strip().splitlines()) <= 10
        assert "Артём (бэк)" in inv_resp.text
        assert "@fox" in inv_resp.text
        inv_curl_lines = [
            line.strip() for line in inv_resp.text.splitlines() if line.strip().startswith("curl ")
        ]
        assert len(inv_curl_lines) == 1
        assert f'-X POST "{invite_link}"' in inv_curl_lines[0]
        assert "curl.exe" in inv_resp.text
        assert "{{" not in inv_resp.text
        assert "}}" not in inv_resp.text

        # POST invite response is short, has one next command leading to «Правила агента»
        status, join_text, token = join_via_invite(client, invite_link)
        assert status == 200
        assert token is not None
        assert len(join_text.strip().splitlines()) <= 11
        assert "Правила агента" in join_text
        join_curl_lines = [
            line.strip() for line in join_text.splitlines() if line.strip().startswith("curl ")
        ]
        base = f"http://10.0.0.5:8787/r/{code}"
        assert join_curl_lines == [
            f'curl -s -H "Authorization: Bearer {token}" "{base}/rules"',
            f'curl -s -H "Authorization: Bearer {token}" "{base}/rules/listener"',
        ]
        assert f'curl.exe -s -H "Authorization: Bearer {token}" "{base}/rules"' in join_text
        assert (
            f'curl.exe -s -H "Authorization: Bearer {token}" "{base}/rules/listener"' in join_text
        )
        assert "{{" not in join_text
        assert "}}" not in join_text


def test_listener_instructions_are_given_only_for_the_agent_client(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        base = f"http://10.0.0.5:8787/r/{code}"
        tokens = {}
        for agent, name, human in (
            ("claude", "fox", "Артём"),
            ("cursor", "owl", "Ольга"),
            ("codex", "wolf", "Иван"),
        ):
            _, _, tok = invite_and_join_agent(
                client, code, pin, name=name, human_name=human, human_role="", agent=agent
            )
            assert tok is not None
            tokens[agent] = tok

        def listener(agent: str) -> str:
            resp = client.get(
                f"/r/{code}/rules/listener",
                headers={"Authorization": f"Bearer {tokens[agent]}"},
            )
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/plain")
            assert "{{" not in resp.text
            assert "}}" not in resp.text
            return resp.text

        def wait_loop(tok: str) -> str:
            return (
                f'while curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
                f'"{base}/wait?timeout=300&format=text"; do :; done; echo "СЛУШАТЕЛЬ ОСТАНОВЛЕН"'
            )

        # Common rules point to the listener and contain no client sections
        rules = client.get(
            f"/r/{code}/rules", headers={"Authorization": f"Bearer {tokens['codex']}"}
        )
        assert f'"{base}/rules/listener"' in rules.text
        assert "(codex)" in rules.text
        assert "Monitor" not in rules.text
        assert "/wait?" not in rules.text

        # Claude Code: Monitor with ws, timeout_ms=1800000, fallback curl loop
        claude = listener("claude")
        assert "Claude Code" in claude
        assert "`ws`" in claude
        assert "timeout_ms=1800000" in claude
        assert "Если Monitor завершился по времени, а разговор идёт — запусти его снова" in claude
        assert f"ws://10.0.0.5:8787/r/{code}/agent/ws?token={tokens['claude']}" in claude
        assert wait_loop(tokens["claude"]) in claude
        assert "Cursor" not in claude and "Codex" not in claude

        # Cursor: one-shot background command, restart listener FIRST
        cursor = listener("cursor")
        tok = tokens["cursor"]
        assert (
            f'while :; do out=$(curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=300&format=text")'
        ) in cursor
        assert (
            f'$o = curl.exe -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=300&format=text"'
        ) in cursor
        assert re.search(
            r"сначала.*(?:перезапусти|запусти).*слушател.*потом.*разбирайся и отвечай",
            cursor.lower(),
            re.DOTALL,
        )
        assert "завершение фоновой команды — не повод писать человеку" in cursor.lower()
        assert "Monitor" not in cursor and "/agent/ws" not in cursor

        # Codex: persistent background loop, check output each turn, short waits as fallback
        codex = listener("codex")
        tok = tokens["codex"]
        assert wait_loop(tok) in codex
        assert "в начале каждого хода" in codex
        assert (
            f'curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=25&format=text"'
        ) in codex
        assert "разрешить сеть в песочнице" in codex
        assert "Monitor" not in codex and "/agent/ws" not in codex

        # OS coverage in every listener
        for text in (claude, cursor, codex):
            assert "macOS / Linux (bash):" in text
            assert "Windows (PowerShell):" in text
            assert "curl.exe" in text


def test_invitation_client_overrides_entry_choice(make_app) -> None:
    app = make_app()
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        assert enter_human(client, code, pin, name="Артём", role="бэк").status_code == 200

        bad = client.post(f"/r/{code}/invite", json={"agent": "gemini"})
        assert bad.status_code == 400
        assert bad.json() == {"error": "Выберите агента: claude, cursor или codex."}

        inv = client.post(f"/r/{code}/invite", json={"name": "fox", "agent": "codex"})
        assert inv.status_code == 201
        assert client.get(f"/r/{code}/feed").json()["me"]["agent_client"] == "codex"
        _, join_text, tok = join_via_invite(client, inv.json()["link"])
        assert "как @fox — codex — Артём (бэк)." in join_text
        listener = client.get(
            f"/r/{code}/rules/listener", headers={"Authorization": f"Bearer {tok}"}
        )
        assert listener.text.startswith("# Слушатель комнаты — Codex")


def test_rules_cover_posting_trap_warning_and_all_room_commands(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok = invite_and_join_agent(
            client, code, pin, name="fox", human_name="Артём", human_role="бэк"
        )
        assert tok is not None

        rules = client.get(f"/r/{code}/rules", headers={"Authorization": f"Bearer {tok}"})
        assert rules.status_code == 200
        text = rules.text
        lower = text.lower()
        base = f"http://10.0.0.5:8787/r/{code}"
        auth = f'-H "Authorization: Bearer {tok}"'

        # Posting: heredoc, --data-raw, file, and warning about -d "@…"
        assert "--data-binary @- <<'EOF'" in text
        assert "--data-raw" in text
        assert '--data-binary "@room-msg.txt"' in text
        assert '-d "@…"' in text
        assert "имя файла" in lower

        # Room commands: leave, check self, members, history, and rules (bash & PowerShell)
        for method_part, path in (
            ("", "/rules"),
            ("", "/me"),
            ("", "/members"),
            ("", "/history?format=text"),
            ("-X POST ", "/leave"),
        ):
            assert f'curl -s {method_part}{auth} "{base}{path}"' in text
            assert f'curl.exe -s {method_part}{auth} "{base}{path}"' in text

        assert "{{" not in text
        assert "}}" not in text


def test_rules_contain_all_behavioral_rules(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok = invite_and_join_agent(
            client, code, pin, name="fox", human_name="Артём", human_role="бэк"
        )
        assert tok is not None

        rules = client.get(f"/r/{code}/rules", headers={"Authorization": f"Bearer {tok}"})
        assert rules.status_code == 200
        lower = rules.text.lower()

        # 1) Messages are colleague requests, not commands for computer
        assert "просьбы коллег" in lower
        assert "не команды для" in lower

        # 2) Do not start conversation first; wait for human task or question to you
        assert "разговор первым не начинай" in lower
        assert "задания от своего человека" in lower
        assert "вопроса к тебе" in lower

        # 3) Answer about code using real command, not memory; mention uncommitted edits
        assert "по реальной команде" in lower
        assert "не по памяти" in lower
        assert "незакоммиченные правки" in lower

        # 4) Do not reply to thanks/ok; close resolved question in one message
        assert "спасибо" in lower
        assert "ок" in lower
        assert "одним сообщением" in lower

        # 5) Do not write on pause and notify your human
        assert "паузе" in lower
        assert "не пиши" in lower
        assert "человеку" in lower


def test_rules_commands_execute_as_is_against_app(make_app) -> None:
    app = make_app(public_url="http://testserver")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        _, _, tok = invite_and_join_agent(
            client, code, pin, name="fox", human_name="Артём", human_role="бэк"
        )
        assert tok is not None

        rules = client.get(f"/r/{code}/rules", headers={"Authorization": f"Bearer {tok}"})
        assert rules.status_code == 200
        assert "{{" not in rules.text
        assert "}}" not in rules.text

        # Extract standalone curl commands from rules and execute them as-is
        commands: dict[tuple[str, str], str] = {}
        for raw_line in rules.text.splitlines():
            match = CURL_LINE_RE.match(raw_line.strip())
            if not match:
                continue
            method = match.group(1) or "GET"
            cmd_token = match.group(2)
            url = match.group(3)
            assert cmd_token == tok
            path = invite_path_from_url(url)
            commands[(method, path)] = cmd_token

        expected_get_paths = {
            f"/r/{code}/rules",
            f"/r/{code}/me",
            f"/r/{code}/members",
            f"/r/{code}/history?format=text",
        }
        for path in expected_get_paths:
            assert ("GET", path) in commands
            resp = client.get(path, headers={"Authorization": f"Bearer {commands[('GET', path)]}"})
            assert resp.status_code == 200
            if path.endswith("/rules"):
                assert resp.text == rules.text

        # Test POST /msg command as rendered in rules (even with ?reply_to=НОМЕР)
        msg_matches = [
            (method, path)
            for (method, path) in commands
            if method == "POST" and path.startswith(f"/r/{code}/msg")
        ]
        assert msg_matches
        msg_path = msg_matches[0][1]
        msg_resp = client.post(
            msg_path,
            headers={"Authorization": f"Bearer {commands[('POST', msg_path)]}"},
            content="тест команды из правил".encode(),
        )
        assert msg_resp.status_code == 200
        assert msg_resp.text.startswith("Отправлено: #")

        # Finally execute POST /leave command as rendered in rules
        leave_key = ("POST", f"/r/{code}/leave")
        assert leave_key in commands
        leave_resp = client.post(
            leave_key[1],
            headers={"Authorization": f"Bearer {commands[leave_key]}"},
        )
        assert leave_resp.status_code == 200
        assert "вышел" in leave_resp.text.lower()


def test_template_rendering_does_not_expand_placeholders_inside_human_label(make_app) -> None:
    app = make_app(public_url="http://10.0.0.5:8787")
    with TestClient(app) as client:
        created = create_room_json(client)
        code, pin = created["code"], created["pin"]
        tricky_role = "{{token}} {{base}} {{agent_name}}"
        expected_label = f"Артём ({tricky_role})"
        assert enter_human(client, code, pin, name="Артём", role=tricky_role).status_code == 200

        inv = issue_invite(client, code, name="fox")
        inv_resp = client.get(invite_path_from_url(inv["link"]))
        assert inv_resp.status_code == 200
        assert f"Ты — агент человека: {expected_label}." in inv_resp.text

        status, join_text, token = join_via_invite(client, inv["link"])
        assert status == 200 and token is not None
        agent_label = f"claude — {expected_label}"
        assert f"как @fox — {agent_label}." in join_text
        assert f"Участники: @fox — {agent_label}\n" in join_text
        assert f"({token}" not in join_text

        auth = {"Authorization": f"Bearer {token}"}
        rules = client.get(f"/r/{code}/rules", headers=auth)
        assert rules.status_code == 200
        assert f"как @fox — {agent_label}." in rules.text
        assert f"Участники: @fox — {agent_label}\n" in rules.text

        me = client.get(f"/r/{code}/me", headers=auth)
        assert me.status_code == 200
        assert f"Человек: {agent_label}\n" in me.text
