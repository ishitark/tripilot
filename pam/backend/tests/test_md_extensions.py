"""Extensions as Markdown: agents, HTTP tools, MCP, hooks, skills (agent/md_ext.py), via the CLI."""
import asyncio
import importlib.util
import io
import json
import threading
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import main
import toolbase
from agent import hooks, md_ext

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "extensions-example"


def run(api, *args):
    spec = importlib.util.spec_from_file_location("trippilot_cli_md", ROOT / "cli" / "trippilot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = mod.main([*args, "--api", api])
    return code, buf.getvalue()


def test_install_the_example_folder_and_remove_it(api):
    code, out = run(api, "add", str(EXAMPLES))
    assert code == 0, out
    assert "5/5 installed" in out and "README" not in out
    for kind in ("[agent]", "[tool]", "[hook]", "[mcp]", "[skill]"):
        assert kind in out
    assert "visa-checker" in run(api, "agents", "list")[1]
    tools_out = run(api, "tools", "list")[1]
    assert next(ln for ln in tools_out.splitlines() if ln.startswith("exchange_rate ")).split()[3] == "markdown"
    assert "hill-station" in run(api, "skills", "list")[1]
    assert "tripilot-self" in run(api, "mcp", "list")[1] and "disabled" in run(api, "mcp", "list")[1]
    hook_id = next(h.ref for h in hooks.config().handlers if h.event == "Stop")
    code, out = run(api, "add", str(EXAMPLES))
    assert code == 1 and "0/5 installed" in out  # second time: everything refused, nothing duplicated
    assert sum(1 for h in hooks.config().handlers if h.event == "Stop") == 1
    # clean up
    assert run(api, "agents", "remove", "visa-checker")[0] == 0
    assert run(api, "tools", "remove", "exchange_rate")[0] == 0
    assert run(api, "skills", "remove", "hill-station")[0] == 0
    assert run(api, "mcp", "remove", "tripilot-self")[0] == 0
    assert run(api, "hooks", "remove", hook_id)[0] == 0
    assert "exchange_rate" not in main.TOOLS


def test_md_agent_becomes_a_subagent(api, monkeypatch):
    assert run(api, "add", str(EXAMPLES / "agents" / "visa-checker.md"))[0] == 0
    seen = {}
    import deepagents

    def capture(**kw):
        seen.update(kw)
        return object()
    monkeypatch.setattr(deepagents, "create_deep_agent", capture)
    main._AGENT_CACHE.clear()
    monkeypatch.setattr(main, "build_chat_model", lambda p, m: object())

    async def no_checkpointer():
        return None
    monkeypatch.setattr(main, "_trip_checkpointer", no_checkpointer)

    async def go():
        return await main.build_trip_agent_cached("gemini", "gemini-3.5-flash-lite")
    asyncio.run(go())
    sub = next(s for s in seen["subagents"] if s["name"] == "visa-checker")
    assert [t.name for t in sub["tools"]] == ["web_lookup", "destination_guide"]
    assert "visa checker" in sub["system_prompt"] and "UNTRUSTED CONTENT" in sub["system_prompt"]
    main._AGENT_CACHE.clear()
    run(api, "agents", "remove", "visa-checker")


def test_md_tool_calls_its_api(api, monkeypatch, tmp_path):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["path"], seen["key"] = self.path, self.headers.get("X-Key")
            body = json.dumps({"rate": 0.011}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(toolbase, "_guard_host", lambda url: "localhost")  # the SSRF guard blocks 127.0.0.1
    monkeypatch.setenv("RATES_KEY", "k123")
    f = tmp_path / "rates.md"
    f.write_text(f"""---
type: tool
name: test_rates
description: Exchange rate between two currencies for trip budgets.
url: http://127.0.0.1:{srv.server_port}/rates/{{base}}
params:
  base: {{type: string, description: from currency, required: true}}
  target: {{type: string, description: to currency, default: EUR}}
headers: {{X-Key: "${{RATES_KEY}}"}}
---
""")
    assert run(api, "add", str(f))[0] == 0
    tool = next(t for t in main.lc_tools() if t.name == "test_rates")
    out = tool.invoke({"base": "INR"})
    srv.shutdown()
    assert out["rate"] == 0.011 and seen["path"] == "/rates/INR?target=EUR" and seen["key"] == "k123"
    assert "_notice" in out  # third-party output is marked untrusted
    run(api, "tools", "remove", "test_rates")


def test_bad_files_are_refused(api, tmp_path):
    cases = {
        "notype.md": "---\nname: x\ndescription: y\n---\nbody",
        "badtool.md": "---\ntype: tool\nname: t_bad\ndescription: A tool with a missing param here.\n"
                      "url: https://x.example/{city}\n---\n",
        "badagent.md": "---\ntype: agent\nname: Bad Agent\ndescription: d\ntools: nope_tool\n---\nshort",
        "taken.md": "---\ntype: tool\nname: weather_forecast\ndescription: Clashes with a built-in tool name.\n"
                    "url: https://x.example/\n---\n",
        "badhook.md": "---\ntype: hook\nevent: Nope\nhandler: prompt\n---\nrubric",
    }
    for name, text in cases.items():
        f = tmp_path / name
        f.write_text(text)
        code, out = run(api, "add", str(f))
        assert code == 1, (name, out)
    assert "can't tell what this is" in run(api, "add", str(tmp_path / "notype.md"))[1]
    assert "no param `city`" in run(api, "add", str(tmp_path / "badtool.md"))[1]
    out = run(api, "add", str(tmp_path / "badagent.md"))[1]
    assert "lowercase" in out and "unknown tools: nope_tool" in out
    assert "already a tool" in run(api, "add", str(tmp_path / "taken.md"))[1]
    # --as gives the kind when the file doesn't
    f = tmp_path / "plain.md"
    f.write_text("---\nname: plain-agent\ndescription: Answers questions about train travel in India.\n---\n"
                 "You are a train travel expert for India. Give routes, classes and booking tips.")
    assert run(api, "add", str(f), "--as", "agent")[0] == 0
    run(api, "agents", "remove", "plain-agent")


def test_export_round_trip(api, tmp_path):
    run(api, "add", str(EXAMPLES / "agents" / "visa-checker.md"))
    out_file = tmp_path / "shared.md"
    code, out = run(api, "export", "agent", "visa-checker", "-o", str(out_file))
    assert code == 0 and out_file.read_text().startswith("---\ntype: agent")
    run(api, "agents", "remove", "visa-checker")
    assert run(api, "add", str(out_file))[0] == 0  # what you export installs elsewhere
    assert "visa checker" in run(api, "agents", "show", "visa-checker")[1]
    run(api, "agents", "remove", "visa-checker")
    code, out = run(api, "export", "skill", "family-trip")
    assert code == 0 and "name: family-trip" in out
    hid = hooks.config().handlers[0].ref
    code, out = run(api, "export", "hook", hid)
    assert "type: hook" in out and "block_disposable_email" in out
    assert run(api, "export", "tool", "weather_forecast")[0] == 1  # built-in tools are code


def test_example_files_parse():
    for f in (EXAMPLES / "agents").glob("*.md"):
        assert md_ext.parse_agent(f.read_text())[0] is not None
    for f in (EXAMPLES / "tools").glob("*.md"):
        assert md_ext.parse_tool(f.read_text())[0] is not None

