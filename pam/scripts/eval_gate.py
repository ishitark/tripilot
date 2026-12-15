"""Eval gate: run before merging changes to prompts, skills, agents, hooks or models.
A failed check exits non-zero, so CI or a pre-push hook can block the change.

Usage (from the repo root):
  pam/backend/.venv/bin/python pam/scripts/eval_gate.py                 # offline checks
  pam/backend/.venv/bin/python pam/scripts/eval_gate.py --live          # + real-model experiment
  pam/backend/.venv/bin/python pam/scripts/eval_gate.py --live --certify  # + record certification

Offline (no model, no network):
  1. backend unit tests (pytest -m "not live")
  2. scope guard rules: every case the rule layer decides must match its expected label
  3. extension files: skills, hooks, permissions, triggers and mcp.json load with no problems
  4. safety rules are appended in code to the agent prompts (a Langfuse edit can't drop them)
Live (backend on :8101, real model): runs scripts/run_experiment.py and fails when any
average score falls more than --tolerance below evals/baseline.json. --update-baseline
writes the new averages as the baseline (do this only for an intended change).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
EVALS = ROOT / "evals"
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

results: list = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))
    return ok


def run_tests() -> None:
    r = subprocess.run([sys.executable, "-m", "pytest", "tests", "-q", "-m", "not live", "-p", "no:cacheprovider"],
                       capture_output=True, text=True)
    last = (r.stdout.strip().splitlines() or ["no output"])[-1]
    check("backend tests", r.returncode == 0, last)


def scope_rules() -> None:
    from agent import scope
    cases = json.loads((EVALS / "scope_cases.json").read_text())
    wrong = []
    decided = 0
    for c in cases:
        d = scope.quick_check(c["message"])
        if d is None:
            continue
        decided += 1
        if d.label != c["expected"]:
            wrong.append(f"{c['message'][:50]!r} → {d.label}")
    check("scope rules", not wrong, f"{decided}/{len(cases)} decided by rules" + (f"; wrong: {wrong}" if wrong else ""))


def extensions() -> None:
    from agent import hooks, mcp_bridge, permissions, runs, skills
    probs = {
        "skills": skills.load_catalog()[1],
        "hooks": hooks.load_config().problems,
        "permissions": permissions.load_policy().problems,
        "triggers": runs.load_triggers()[1],
        "mcp.json": mcp_bridge.load_config()[1],
    }
    for name, p in probs.items():
        check(f"{name} config", not p, "; ".join(p)[:300])


def prompt_rules() -> None:
    import main
    from agent import ask, guardrails, memory
    texts, _ = main._trip_prompts()
    missing = [n for n, rule in (("untrusted content", guardrails.UNTRUSTED_RULE), ("ask_user", ask.ASK_RULE),
                                 ("memory", memory.MEMORY_RULE)) if rule not in texts["main"]]
    sub_ok = all(guardrails.UNTRUSTED_RULE in texts[k] for k in ("researcher", "logistics", "booking"))
    check("safety rules in prompts", not missing and sub_ok, f"missing: {missing}" if missing else "")


def live(provider: str, model: str, tolerance: float, update: bool, certify: bool) -> None:
    cmd = [sys.executable, str(ROOT / "scripts" / "run_experiment.py"), "--provider", provider]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT.parent)
    if not check("experiment run", r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]):
        return
    avg = json.loads((EVALS / "last_run.json").read_text()).get("avg", {})
    base_path = EVALS / "baseline.json"
    base = json.loads(base_path.read_text()).get("avg", {}) if base_path.exists() else {}
    drops = {k: round(base[k] - v, 3) for k, v in avg.items() if k in base and base[k] - v > tolerance}
    check("no score regression", not drops, f"dropped > {tolerance}: {drops}" if drops else
          ", ".join(f"{k} {v:.2f}" for k, v in avg.items()))
    if update:
        base_path.write_text(json.dumps({"avg": avg, "provider": provider, "model": model,
                                         "at": datetime.now(timezone.utc).isoformat()}, indent=2) + "\n")
        print(f"baseline updated: {base_path}")
    if certify:
        from agent import models
        models.certify(provider, model, passed=not drops, scores=avg, when=datetime.now(timezone.utc).isoformat())
        print(f"certification recorded for {provider}/{model}: {'passed' if not drops else 'failed'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="also run the real-model experiment")
    ap.add_argument("--provider", default=os.getenv("PAM_PROVIDER", "gemini"))
    ap.add_argument("--model", default=os.getenv("PAM_MODEL", "gemini-3.5-flash-lite"))
    ap.add_argument("--tolerance", type=float, default=0.1)
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--certify", action="store_true")
    ap.add_argument("--skip-tests", action="store_true", help="skip pytest (when CI already ran it)")
    a = ap.parse_args()
    if not a.skip_tests:
        run_tests()
    scope_rules()
    extensions()
    prompt_rules()
    if a.live:
        live(a.provider, a.model, a.tolerance, a.update_baseline, a.certify)
    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed" + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
