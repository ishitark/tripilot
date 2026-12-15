"""`trippilot skills|mcp|hooks|permissions|memory|schedules|doctor` against the real backend."""
import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

from agent import permissions

CLI = Path(__file__).resolve().parents[2] / "cli" / "trippilot.py"


def _cli():
    spec = importlib.util.spec_from_file_location("trippilot_cli_m", CLI)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(api, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = _cli().main([*args, "--api", api])
    return code, buf.getvalue()


def test_skills_add_from_folder_show_remove(api, tmp_path):
    d = tmp_path / "pet-trip"
    (d / "references").mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: pet-trip\ndescription: Trips with pets.\n---\n# Pets\n")
    (d / "references" / "stays.md").write_text("- Pet-friendly stays")
    (d / "photo.png").write_bytes(b"\x89PNG")
    code, out = run(api, "skills", "add", str(d))
    assert code == 0 and "✓ Added skill `pet-trip`" in out and "skipped photo.png" in out
    code, out = run(api, "skills", "list")
    assert "pet-trip" in out and "family-trip" in out
    assert "references/stays.md" in run(api, "skills", "show", "pet-trip")[1]
    code, out = run(api, "skills", "add", str(d))
    assert code == 1 and "--force" in out
    assert run(api, "skills", "add", str(d), "--force")[0] == 0
    assert run(api, "skills", "remove", "pet-trip")[0] == 0
    code, out = run(api, "skills", "remove", "pet-trip")
    assert code == 1 and "No skill" in out


def test_mcp_add_list_remove(api):
    code, out = run(api, "mcp", "add", "self", f"{api}/mcp/", "--header", "Authorization: Bearer ${PAM_TOKEN}")
    assert code == 0 and "status: ok" in out and "mcp__self__weather_forecast" in out
    code, out = run(api, "mcp", "list")
    assert "self" in out and "ok (" in out and "TripPilot's own MCP server" in out
    assert "mcp__self__weather_forecast" in run(api, "mcp", "tools")[1]
    code, out = run(api, "mcp", "add", "local", "npx-server", "--type", "http")
    assert code == 1 and "http(s)" in out
    assert run(api, "mcp", "remove", "self")[0] == 0
    assert "no MCP servers" in run(api, "mcp", "list")[1]


def test_hooks_add_list_remove(api):
    code, out = run(api, "hooks", "add", "PreToolUse", "--matcher", "book_.*", "--url",
                    "https://hooks.example/check", "--timeout", "3", "--fail-mode", "closed")
    assert code == 0 and "id: PreToolUse." in out
    hid = out.split("id: ")[1].split()[0]
    code, out = run(api, "hooks", "list")
    assert hid in out and "https://hooks.example/check" in out and "fail closed" in out
    assert "block_disposable_email" in run(api, "hooks", "functions")[1]
    code, out = run(api, "hooks", "add", "Stop", "--function", "x", "--prompt", "y")
    assert code == 2 and "exactly one" in out
    code, out = run(api, "hooks", "add", "Nope", "--function", "block_disposable_email")
    assert code == 1 and "Unknown event" in out
    assert run(api, "hooks", "remove", hid)[0] == 0


def test_permissions(api):
    code, out = run(api, "permissions", "deny", "currency")
    assert code == 0 and permissions.policy().decide("currency") == "deny"
    assert "deny:   " in run(api, "permissions", "list")[1] and "currency" in run(api, "permissions", "list")[1]
    assert run(api, "permissions", "remove", "deny", "currency")[0] == 0
    assert permissions.policy().decide("currency") == "allow"
    code, out = run(api, "permissions", "lock", "email_*")
    assert code == 0 and "locked: email_*" in run(api, "permissions", "list")[1]
    run(api, "permissions", "remove", "lock", "email_*")


def test_memory_and_schedules(api):
    code, out = run(api, "memory", "add", "Prefers trains over flights")
    assert code == 0 and "Remembered" in out
    fid = run(api, "memory", "list")[1].split()[0]
    assert run(api, "memory", "forget", fid)[0] == 0
    code, out = run(api, "schedules", "add", "0 9 * * 1", "Weather for my saved trips")
    assert code == 0 and "Scheduled s_" in out
    sid = out.split("Scheduled ")[1].split(":")[0]
    assert "every Monday at 09:00" in run(api, "schedules", "list")[1]
    assert run(api, "schedules", "remove", sid)[0] == 0
    assert run(api, "schedules", "add", "bad cron", "x")[0] == 1


def test_doctor_and_json(api):
    code, out = run(api, "doctor")
    assert code == 0 and "✓ skills" in out and "✓ hooks" in out
    code, out = run(api, "skills", "list", "--json")
    assert any(s["name"] == "family-trip" for s in json.loads(out)["skills"])


def test_memory_edit_with_text_and_editor(api, monkeypatch):
    run(api, "memory", "add", "Vegetarian")
    fid = run(api, "memory", "list")[1].split()[0]
    code, out = run(api, "memory", "edit", fid, "Vegetarian, no eggs")
    assert code == 0 and "Updated: Vegetarian, no eggs" in out
    monkeypatch.setenv("EDITOR", "sed -i s/eggs/onions/")  # a non-interactive "editor"
    monkeypatch.delenv("VISUAL", raising=False)
    code, out = run(api, "memory", "edit", fid)
    assert code == 0 and "no onions" in out
    assert run(api, "memory", "edit", "nope", "x")[0] == 1
    run(api, "memory", "forget", fid)


def test_prompt_list_show_edit_reset(api, tmp_path):
    code, out = run(api, "prompt", "list")
    assert code == 0 and "main" in out and "booking" in out
    code, out = run(api, "prompt", "show", "main", "--full")
    assert "HOUSE RULES (AGENTS.md)" in out and "UNTRUSTED CONTENT" in out
    f = tmp_path / "main.md"
    f.write_text("You are TripPilot. Plan Indian trips with real weather, real places and budgets that add up.")
    code, out = run(api, "prompt", "edit", "main", "--file", str(f), "--local")
    assert code == 0 and "local override" in out
    assert "local override" in run(api, "prompt", "list")[1]
    assert run(api, "prompt", "show", "main")[1].count("Plan Indian trips") == 1
    assert run(api, "prompt", "reset", "main")[0] == 0
    code, out = run(api, "prompt", "edit", "main", "--text", "short", "--local")
    assert code == 1 and "too short" in out
    assert run(api, "prompt", "show")[0] == 2


def test_instructions_show_and_edit(api, monkeypatch, tmp_path):
    before = run(api, "instructions", "show")[1]
    assert "TripPilot instructions" in before
    ed = tmp_path / "ed.sh"
    ed.write_text('#!/bin/sh\necho "- Mention one local festival if the dates match." >> "$1"\n')
    ed.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(ed))
    monkeypatch.delenv("VISUAL", raising=False)
    code, out = run(api, "instructions", "edit")
    assert code == 0 and "Saved AGENTS.md" in out
    assert "local festival" in run(api, "prompt", "show", "main", "--full")[1]
    assert run(api, "instructions", "edit", "--text", before.strip())[0] == 0


def test_editor_failure_exits_nonzero(api, monkeypatch):
    monkeypatch.setenv("EDITOR", "false")
    monkeypatch.delenv("VISUAL", raising=False)
    code, out = run(api, "instructions", "edit")
    assert code == 1 and "nothing saved" in out


def test_tools_list_show_edit_and_switches(api):
    import main
    code, out = run(api, "tools", "list")
    assert code == 0 and "weather_forecast" in out and "book_cab" in out
    line = next(ln for ln in out.splitlines() if ln.startswith("book_cab "))
    assert " asks " in line and "booking" in line
    assert next(ln for ln in out.splitlines() if ln.startswith("gmail_send ")).split()[1] == "off"
    code, out = run(api, "tools", "show", "weather_forecast")
    assert "Arguments:" in out and "city" in out

    new = "Daily forecast for a city on real trip dates (max 16 days ahead). Use before planning days."
    code, out = run(api, "tools", "edit", "weather_forecast", "--text", new)
    assert code == 0 and "Updated the description" in out
    assert "* Daily forecast" in run(api, "tools", "list")[1]
    assert next(t for t in main.lc_tools() if t.name == "weather_forecast").description == new
    assert "Original description:" in run(api, "tools", "show", "weather_forecast")[1]
    assert run(api, "tools", "reset", "weather_forecast")[0] == 0
    assert run(api, "tools", "edit", "weather_forecast", "--text", "too short")[0] == 1

    assert run(api, "tools", "disable", "currency")[0] == 0
    assert next(ln for ln in run(api, "tools", "list")[1].splitlines() if ln.startswith("currency ")).split()[1] == "off"
    assert run(api, "tools", "enable", "currency")[0] == 0
    assert run(api, "tools", "ask", "currency")[0] == 0
    assert next(ln for ln in run(api, "tools", "list")[1].splitlines() if ln.startswith("currency ")).split()[1] == "asks"
    assert run(api, "tools", "auto", "currency")[0] == 0
    code, out = run(api, "tools", "auto", "book_cab")
    assert code == 0 and "runs without asking" in out
    assert run(api, "tools", "ask", "book_cab")[0] == 0
    assert next(ln for ln in run(api, "tools", "list")[1].splitlines() if ln.startswith("book_cab ")).split()[1] == "asks"
    code, out = run(api, "tools", "enable", "gmail_send")
    assert code == 1 and "can't be turned on" in out
    assert run(api, "tools", "show", "nope")[0] == 1
    run(api, "permissions", "remove", "ask", "book_cab")


def test_settings_show_set_unset_edit(api, monkeypatch, tmp_path):
    code, out = run(api, "settings", "show")
    assert code == 0 and "permissions.defaultMode" in out and "(locked)" in out and "Sources" in out
    assert run(api, "settings", "get", "permissions.defaultMode")[1].strip() == '"accept-writes"'
    code, out = run(api, "settings", "set", "budgets.runMaxTools", "6", "--local")
    assert code == 0 and "settings.local.json" in out
    assert run(api, "settings", "get", "budgets.runMaxTools")[1].strip() == "6"
    code, out = run(api, "settings", "set", "guardrails.maskInput", "false", "--local")
    assert code == 1 and "locked" in out
    assert run(api, "settings", "set", "budgets.runMaxTools", "-2")[0] == 1
    assert run(api, "settings", "unset", "budgets.runMaxTools", "--local")[0] == 0
    ed = tmp_path / "ed.sh"
    ed.write_text('#!/bin/sh\necho "{ broken" > "$1"\n')
    ed.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(ed))
    monkeypatch.delenv("VISUAL", raising=False)
    code, out = run(api, "settings", "edit", "--local")
    assert code == 1 and "Not valid JSON" in out
    assert "✓ settings" in run(api, "doctor")[1]


def test_session_show_mode_refresh(api):
    import asyncio
    import main
    asyncio.run(main._session_snapshot("t_cli_sess"))
    code, out = run(api, "session", "show", "t_cli_sess")
    assert code == 0 and "Snapshot:" in out and "Up to date" in out
    code, out = run(api, "session", "mode", "t_cli_sess", "plan")
    assert code == 0 and "plan" in out
    assert run(api, "session", "mode", "t_cli_sess")[1].strip() == "plan"
    assert run(api, "session", "mode", "t_cli_sess", "yolo")[0] == 1
    run(api, "session", "mode", "t_cli_sess", "reset")
    before = run(api, "instructions", "show")[1]
    run(api, "instructions", "edit", "--text", before.strip() + "\n- Mention one hill station nearby.")
    code, out = run(api, "session", "show", "t_cli_sess")
    assert "Config changed since" in out and "prompts: main" in out
    code, out = run(api, "session", "refresh", "t_cli_sess")
    assert code == 0 and "Moved to the latest config" in out
    assert "Up to date" in run(api, "session", "show", "t_cli_sess")[1]
    run(api, "instructions", "edit", "--text", before.strip())
