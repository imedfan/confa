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
        assert len(join_text.strip().splitlines()) <= 8
        assert "Правила агента" in join_text
        join_curl_lines = [
            line.strip() for line in join_text.splitlines() if line.strip().startswith("curl ")
        ]
        assert len(join_curl_lines) == 1
        assert (
            join_curl_lines[0]
            == f'curl -s -H "Authorization: Bearer {token}" "http://10.0.0.5:8787/r/{code}/rules"'
        )
        assert (
            f'curl.exe -s -H "Authorization: Bearer {token}" "http://10.0.0.5:8787/r/{code}/rules"'
            in join_text
        )
        assert "{{" not in join_text
        assert "}}" not in join_text


def test_rules_contain_client_sections_claude_cursor_codex_and_os_variants(make_app) -> None:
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
        assert rules.headers["content-type"].startswith("text/plain")
        text = rules.text
        lower = text.lower()
        base = f"http://10.0.0.5:8787/r/{code}"

        # Claude Code: Monitor with ws, timeout_ms=1800000, fallback curl loop
        assert "Claude Code" in text
        assert "Monitor" in text
        assert "`ws`" in text
        assert "timeout_ms=1800000" in text
        assert "Если Monitor завершился по времени, а разговор идёт — запусти его снова" in text
        assert f"ws://10.0.0.5:8787/r/{code}/agent/ws?token={tok}" in text
        assert (
            f'while curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=300&format=text"; do :; done; echo "СЛУШАТЕЛЬ ОСТАНОВЛЕН"'
        ) in text

        # Cursor: one-shot background command (bash & PowerShell), restart listener FIRST,
        # finishing background command is not a reason to write to human
        assert "Cursor" in text
        assert (
            f'while :; do out=$(curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=300&format=text")'
        ) in text
        assert (
            f'$o = curl.exe -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=300&format=text"'
        ) in text
        assert re.search(
            r"сначала.*(?:перезапусти|запусти).*слушател.*потом.*разбирайся и отвечай",
            lower,
            re.DOTALL,
        )
        assert "завершение фоновой команды — не повод писать человеку" in lower
        assert "итог" in lower
        assert "важное" in lower
        assert "вопрос" in lower

        # Codex and others: short waits in turn + ask human to allow network in sandbox on error
        assert "Codex" in text
        assert (
            f'curl -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=25&format=text"'
        ) in text
        assert (
            f'curl.exe -s --fail-with-body -H "Authorization: Bearer {tok}" '
            f'"{base}/wait?timeout=25&format=text"'
        ) in text
        assert "ошибкой соединения" in lower
        assert "разрешить сеть в песочнице" in lower

        # OS coverage: Windows (PowerShell, curl.exe), macOS and Linux
        assert "Windows" in text
        assert "PowerShell" in text
        assert "curl.exe" in text
        assert "macOS" in text
        assert "Linux" in text

        assert "{{" not in text
        assert "}}" not in text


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
        assert f"как @fox — {expected_label}." in join_text
        assert f"Участники: @fox — {expected_label}\n" in join_text
        assert f"({token}" not in join_text

        auth = {"Authorization": f"Bearer {token}"}
        rules = client.get(f"/r/{code}/rules", headers=auth)
        assert rules.status_code == 200
        assert f"как @fox — {expected_label}." in rules.text
        assert f"Участники: @fox — {expected_label}\n" in rules.text

        me = client.get(f"/r/{code}/me", headers=auth)
        assert me.status_code == 200
        assert f"Человек: {expected_label}\n" in me.text
