"""Agent Skills catalog/validation, AGENTS.md, slash commands (agent/skills.py, agent/commands.py)."""
import asyncio
import json
from types import SimpleNamespace

import main
from agent import commands as cmds
from agent import skills as sk


def test_shipped_skills_are_valid_travel_skills():
    skills, problems = sk.load_catalog()
    assert problems == []
    assert {s.name for s in skills} == {"family-trip", "monsoon-travel", "budget-weekend"}
    bw = next(s for s in skills if s.name == "budget-weekend")
    assert "references/costs.md" in bw.files
    assert sk.instruction_sources() == ["/memory/AGENTS.md"]


def _write(root, name, front, body="# x\n"):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\n{front}\n---\n{body}")
    return d


def test_invalid_skills_skipped_and_reported(tmp_path):
    _write(tmp_path, "good-one", "name: good-one\ndescription: Does a thing.\nfoo: bar")
    _write(tmp_path, "Bad_Name", "name: Bad_Name\ndescription: x")
    _write(tmp_path, "mismatch", "name: other\ndescription: x")
    _write(tmp_path, "no-desc", "name: no-desc")
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "SKILL.md").write_text("no frontmatter here")
    (tmp_path / "flat.md").write_text("# old style")
    d = _write(tmp_path, "with-scripts", "name: with-scripts\ndescription: Has scripts.")
    (d / "scripts").mkdir()
    (d / "scripts" / "run.py").write_text("print(1)")
    skills, problems = sk.load_catalog(tmp_path)
    assert {s.name for s in skills} == {"good-one", "with-scripts"}
    good = next(s for s in skills if s.name == "good-one")
    assert good.metadata["foo"] == "bar" and "unknown frontmatter" in good.warnings[0]
    assert "code-exec" in next(s for s in skills if s.name == "with-scripts").warnings[0]
    text = "\n".join(problems)
    for frag in ("Bad_Name", "must match its folder", "description` is required", "frontmatter", "flat skill"):
        assert frag in text


def test_skill_invocation_rewrites_request():
    skills, _ = sk.load_catalog()
    out = sk.invocation("/family-trip 4 days in Ooty with my parents", skills)
    assert out.startswith("4 days in Ooty with my parents")
    assert "/skills/family-trip/SKILL.md" in out
    assert sk.invocation("/no-such-skill hi", skills) is None
    assert sk.invocation("plan goa", skills) is None


def test_command_parse():
    assert cmds.parse("/compact keep the hotel shortlist") == ("compact", "keep the hotel shortlist")
    assert cmds.parse("/help") == ("help", "")
    assert cmds.parse("/family-trip x") is None and cmds.parse("help") is None


def _stream(msg, tid):
    async def go():
        return [json.loads(f[6:]) async for f in main.stream_agent_events(msg, tid, "mock", "mock")]
    evs = asyncio.run(go())
    return evs, "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")


def test_help_and_skills_commands_answer_without_agent():
    evs, text = _stream("/help", "t_cmd_help")
    assert "/compact" in text and "/family-trip" in text and evs[-1]["type"] == "done"
    _, text = _stream("/skills", "t_cmd_help")
    assert "monsoon-travel" in text


def test_cost_sums_transcript_usage():
    from tools import db
    tid = "t_cmd_cost"
    db.delete_messages(tid)
    db.add_message(tid, "assistant", "a", [], {"usage": {"input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.01, "tool_calls": 3}})
    db.add_message(tid, "assistant", "b", [], {"usage": {"input_tokens": 500, "output_tokens": 100, "cost_usd": 0.005, "tool_calls": 1}})
    _, text = _stream("/cost", tid)
    assert "1,800" in text and "2 answers" in text and "$0.0150" in text and "Tool calls: 4" in text
    db.delete_messages(tid)


def test_clear_and_compact_move_checkpoint():
    from tools import db
    tid = "t_cmd_clear"
    db.delete_messages(tid)
    db.add_message(tid, "user", "Plan 3 days in Goa")
    _, text = _stream("/compact keep dates", tid)
    assert text.startswith("Compacted") and main._thread_summary(tid)
    first = main._cp_thread(tid)
    _, text = _stream("/clear", tid)
    assert text.startswith("Cleared") and main._cp_thread(tid) not in (tid, first)
    assert main._thread_summary(tid) == ""
    db.delete_messages(tid)
    db.delete_thread_row(tid)


def test_skills_endpoints():
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    names = {s["name"] for s in c.get("/api/skills").json()}
    assert "family-trip" in names
    assert c.get("/api/skills/problems").json() == {"problems": [], "instructions": ["/memory/AGENTS.md"]}
