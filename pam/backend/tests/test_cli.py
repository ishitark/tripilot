"""CLI (pam/cli/trippilot.py) against a real backend on a local port, mock model."""
import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

import main

CLI = Path(__file__).resolve().parents[2] / "cli" / "trippilot.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("trippilot_cli", CLI)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(cli, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli.main(list(args))
    return code, buf.getvalue()


def test_headless_command_json(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    code, out = _run(cli, "--api", api, "--model", "mock/mock", "-p", "/help", "--output-format", "json")
    res = json.loads(out)
    assert code == 0 and res["status"] == "complete" and "/compact" in res["result"]
    assert res["thread_id"].startswith("t_")
    assert (tmp_path / "last_thread").read_text() == res["thread_id"]


def test_headless_mock_plan_text_and_continue(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    code, out = _run(cli, "--api", api, "--model", "mock/mock", "-p", "Weather in Goa this weekend?")
    assert code == 0 and out.strip()
    tid = (tmp_path / "last_thread").read_text()
    code, out = _run(cli, "--api", api, "--model", "mock/mock", "--continue", "-p", "/cost",
                     "--output-format", "json")
    assert code == 0 and json.loads(out)["thread_id"] == tid


def test_stream_json_one_event_per_line(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    code, out = _run(cli, "--api", api, "--model", "mock/mock", "-p", "/skills", "--output-format", "stream-json")
    evs = [json.loads(ln) for ln in out.splitlines() if ln.strip()]
    assert code == 0 and evs[0]["type"] == "agent_start" and evs[-1]["type"] == "done"


def test_bad_token_is_reported(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    monkeypatch.setattr(cli, "load_token", lambda: "wrong")  # server and CLI share this process's env
    err = io.StringIO()
    import contextlib
    with contextlib.redirect_stderr(err):
        code, _ = _run(cli, "--api", api, "-p", "/help")
    assert code == 1 and "HTTP 401" in err.getvalue() and "wrong" not in err.getvalue()


def test_turn_collects_approvals_and_question():
    cli = _load_cli()
    t = cli.Turn().run(iter([
        {"type": "text_delta", "content": "Ready to book."},
        {"type": "approval_required", "tool": "book_cab", "args": {"to_place": "Baga"}, "description": "Book a cab"},
        {"type": "done", "status": "awaiting_approval", "trace_id": "x", "usage": {"input_tokens": 5}},
    ]))
    r = t.result("t_1")
    assert r["status"] == "awaiting_approval" and r["pending_approvals"][0]["tool"] == "book_cab"
    q = cli.Turn().run(iter([{"type": "ask_user", "question": "How many?", "options": ["1", "2"]},
                             {"type": "done", "status": "awaiting_input"}]))
    assert q.result("t_1")["question"]["options"] == ["1", "2"]


def test_interactive_session_reads_until_eof(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    lines = iter(["/skills", "", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    code, out = _run(cli, "--api", api, "--model", "mock/mock")
    assert code == 0 and "family-trip" in out and (tmp_path / "last_thread").exists()


def test_decide_without_pending_approval_errors(api, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPPILOT_HOME", str(tmp_path))
    cli = _load_cli()
    import contextlib
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code, _ = _run(cli, "--api", api, "--model", "mock/mock", "--resume", "t_nothing", "--decide", "approve")
    assert code == 1 and "isn't waiting for an approval" in err.getvalue()
    with contextlib.redirect_stderr(err):
        code, _ = _run(cli, "--api", api, "--decide", "approve")
    assert code == 1 and "needs --resume" in err.getvalue()
