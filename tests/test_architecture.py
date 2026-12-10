import ast
from pathlib import Path

from agent_room import Settings
from agent_room.__main__ import build_settings, parse_args

PACKAGE_ROOT = Path(__file__).resolve().parent.parent / "agent_room"
DOMAIN_DIR = PACKAGE_ROOT / "domain"
TEMPLATES_DIR = PACKAGE_ROOT / "templates"


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_domain_modules_do_not_import_web_frameworks() -> None:
    domain_files = sorted(DOMAIN_DIR.rglob("*.py"))
    assert domain_files, "expected domain modules"
    forbidden = {"fastapi", "starlette", "uvicorn"}
    for path in domain_files:
        imports = _imported_roots(path)
        assert not (imports & forbidden), f"{path.name} imports {imports & forbidden}"


def test_package_does_not_use_threading_or_select() -> None:
    package_files = sorted(PACKAGE_ROOT.rglob("*.py"))
    assert package_files
    forbidden = {"threading", "select"}
    for path in package_files:
        imports = _imported_roots(path)
        assert not (imports & forbidden), (
            f"{path.relative_to(PACKAGE_ROOT)} imports {imports & forbidden}"
        )


def test_templates_keep_bash_and_powershell_braces_unescaped() -> None:
    rules_text = "\n".join(
        (TEMPLATES_DIR / f"listener_{client}.md").read_text(encoding="utf-8")
        for client in ("claude", "cursor", "codex")
    )
    assert '{ [ -n "$out" ] && printf \'%s\\n\' "$out"; echo "СЛУШАТЕЛЬ ОСТАНОВЛЕН"; break; }' in (
        rules_text
    )
    assert "{ printf '%s\\n' \"$out\"; break; }" in rules_text
    assert "while ($true) { $o = curl.exe -s --fail-with-body {{auth_header}} {{wait_url}}; " in (
        rules_text
    )
    assert (
        'if ($LASTEXITCODE -ne 0) { if ($o) { $o }; "СЛУШАТЕЛЬ ОСТАНОВЛЕН"; break }; ' in rules_text
    )
    assert "if ($o) { $o; break } }" in rules_text
    assert "{{ " not in rules_text
    assert " }}" not in rules_text


def test_cli_flags_match_legacy_defaults_and_overrides() -> None:
    default_settings = build_settings(parse_args([]))
    assert default_settings == Settings(
        host="127.0.0.1",
        port=8787,
        public_url="",
        data_dir="room-data",
    )

    custom_settings = build_settings(
        parse_args(
            [
                "--host",
                "0.0.0.0",
                "--port",
                "9000",
                "--public-url",
                "http://10.0.0.5:9000",
                "--data",
                "/tmp/custom-room-data",
            ]
        )
    )
    assert custom_settings.host == "0.0.0.0"
    assert custom_settings.port == 9000
    assert custom_settings.public_url == "http://10.0.0.5:9000"
    assert custom_settings.data_dir == "/tmp/custom-room-data"
