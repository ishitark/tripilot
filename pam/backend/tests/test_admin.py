"""Managing extensions: skills, MCP servers, hooks, permission rules (agent/admin.py + /api/admin)."""
import json
import os

from fastapi.testclient import TestClient

import main
from agent import admin, hooks, permissions, skills

SKILL = "---\nname: {name}\ndescription: Plan trips with pets.\n---\n# Pets\nCheck pet-friendly stays.\n"
H = {"x-pam-token": os.getenv("PAM_TOKEN", "")}


def test_add_show_remove_skill(tmp_path):
    ok, msg, d = admin.add_skill("pet-trip", {"SKILL.md": SKILL.format(name="pet-trip"),
                                              "references/stays.md": "- Pet-friendly hotels"}, root=tmp_path)
    assert ok and d["skill"]["files"] == ["references/stays.md"]
    assert not admin.add_skill("pet-trip", {"SKILL.md": SKILL.format(name="pet-trip")}, root=tmp_path)[0]
    assert admin.add_skill("pet-trip", {"SKILL.md": SKILL.format(name="pet-trip")}, overwrite=True, root=tmp_path)[0]
    assert "Pets" in admin.show_skill("pet-trip", root=tmp_path)[2]["text"]
    assert admin.remove_skill("pet-trip", root=tmp_path)[0] and not (tmp_path / "pet-trip").exists()


def test_bad_skills_refused_and_nothing_written(tmp_path):
    cases = [("Bad_Name", {"SKILL.md": "x"}), ("ok", {"README.md": "x"}),
             ("ok", {"SKILL.md": SKILL.format(name="other")}),       # name ≠ folder
             ("ok", {"SKILL.md": SKILL.format(name="ok"), "../escape.md": "x"}),
             ("ok", {"SKILL.md": "no frontmatter"})]
    for name, files in cases:
        ok, msg, _ = admin.add_skill(name, files, root=tmp_path)
        assert not ok and msg, (name, files)
    assert list(tmp_path.iterdir()) == []


def test_mcp_servers(tmp_path, monkeypatch):
    f = tmp_path / "mcp.json"
    ok, _, d = admin.add_mcp_server("maps", {"type": "http", "url": "https://maps.example/mcp",
                                             "headers": {"Authorization": "Bearer ${MAPS_TOKEN}"}}, path=f)
    assert not ok  # MAPS_TOKEN isn't set: refused rather than saved half-working
    monkeypatch.setenv("MAPS_TOKEN", "x")
    ok, _, d = admin.add_mcp_server("maps", {"type": "http", "url": "https://maps.example/mcp",
                                             "headers": {"Authorization": "Bearer ${MAPS_TOKEN}"}}, path=f)
    assert ok and d["warnings"] == []
    ok, _, d = admin.add_mcp_server("raw", {"url": "https://x/mcp",
                                            "headers": {"Authorization": "Bearer sk-abcdefghijklmnopqrstuvwxyz"}}, path=f)
    assert ok and "literal secret" in d["warnings"][0]
    assert not admin.add_mcp_server("local", {"command": "npx", "args": ["srv"]}, path=f)[0]
    assert not admin.add_mcp_server("maps", {"url": "https://other/mcp"}, path=f)[0]  # exists
    assert set(admin.list_mcp_servers(f)["servers"]) == {"maps", "raw"}
    assert admin.remove_mcp_server("raw", f)[0] and not admin.remove_mcp_server("raw", f)[0]


def test_hooks_add_and_remove(tmp_path):
    f = tmp_path / "hooks.json"
    ok, _, d = admin.add_hook("PreToolUse", {"type": "function", "function": "block_disposable_email"},
                              "email_itinerary", path=f)
    assert ok and d["id"] == "PreToolUse.0.0"
    ok, _, d = admin.add_hook("PreToolUse", {"type": "http", "url": "https://hooks.example/check", "timeout": 3},
                              "email_itinerary", path=f)
    assert ok and d["id"] == "PreToolUse.0.1"  # same matcher group
    ok, msg, _ = admin.add_hook("PreToolUse", {"type": "http", "url": "https://hooks.example/check", "timeout": 3},
                                "email_itinerary", path=f)
    assert not ok and "already exists" in msg  # no duplicates
    assert not admin.add_hook("PreToolUse", {"type": "command", "command": "rm"}, "", path=f)[0]
    assert not admin.add_hook("NotAnEvent", {"type": "function", "function": "block_disposable_email"}, path=f)[0]
    assert not admin.add_hook("Stop", {"type": "function", "function": "nope"}, path=f)[0]
    assert len(hooks.load_config(f).handlers) == 2
    assert admin.remove_hook("PreToolUse.0.0", f)[0]
    assert [h.type for h in hooks.load_config(f).handlers] == ["http"]
    assert admin.remove_hook("PreToolUse.0.0", f)[0] and "PreToolUse" not in json.loads(f.read_text())["hooks"]
    assert not admin.remove_hook("garbage", f)[0]


def test_permission_rules(tmp_path):
    f = tmp_path / "permissions.json"
    f.write_text(json.dumps({"permissions": {"allow": [], "ask": [], "deny": []}, "locked": []}))
    ok, msg, _ = admin.change_rule("allow", "book_cab", path=f)
    assert ok and "no longer ask" in msg
    assert not admin.change_rule("allow", "book_cab", path=f)[0]          # duplicate
    assert not admin.change_rule("deny", "bad rule(", path=f)[0]           # invalid
    assert admin.change_rule("locked", "email_*", path=f)[0]
    assert admin.change_rule("allow", "book_cab", add=False, path=f)[0]
    assert json.loads(f.read_text())["locked"] == ["email_*"]


def test_api_end_to_end():
    c = TestClient(main.app)
    up = {"name": "pet-trip", "files": {"SKILL.md": SKILL.format(name="pet-trip")}}
    assert c.post("/api/admin/skills", json=up).status_code == 401  # token gate
    r = c.post("/api/admin/skills", json=up, headers=H)
    assert r.status_code == 200 and "pet-trip" in {s["name"] for s in c.get("/api/skills").json()}
    assert c.get("/api/admin/skills/pet-trip").json()["text"].startswith("---")
    assert c.delete("/api/admin/skills/pet-trip", headers=H).json()["ok"]
    assert c.delete("/api/admin/skills/pet-trip", headers=H).status_code == 404

    r = c.post("/api/admin/hooks", headers=H, json={"event": "Stop", "type": "prompt",
                                                    "prompt": "Did the answer include a budget? $ARGUMENTS"})
    hid = r.json()["id"]
    assert any(h["id"] == hid for h in c.get("/api/hooks").json()["hooks"])
    assert c.delete(f"/api/admin/hooks/{hid}", headers=H).json()["ok"]
    assert "block_disposable_email" in c.get("/api/admin/hook-functions").json()["functions"]

    r = c.post("/api/admin/mcp", headers=H, json={"name": "down", "url": "http://127.0.0.1:9/mcp/"})
    assert r.json()["ok"] and r.json()["status"].startswith("unavailable")
    assert c.delete("/api/admin/mcp/down", headers=H).json()["ok"]

    assert c.post("/api/admin/permissions", headers=H, json={"kind": "deny", "rule": "currency"}).json()["ok"]
    assert permissions.policy().decide("currency") == "deny"
    assert c.post("/api/admin/permissions", headers=H,
                  json={"kind": "deny", "rule": "currency", "remove": True}).json()["ok"]
    assert permissions.policy().decide("currency") == "allow"

    d = c.get("/api/admin/doctor").json()
    assert all(v == [] for v in d["problems"].values()) and "family-trip" in d["skills"]
    # the repo's own files were never touched
    assert not (skills.SKILLS_DIR / "pet-trip").exists()
