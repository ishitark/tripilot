"""Run the `trippilot-v1` dataset against the backend, score, summarize.

Usage:
  /tmp/pamvenv/bin/python pam/scripts/run_experiment.py [--provider mock] [--limit 20]

Reads items from Langfuse dataset `trippilot-v1` (seed via seed_dataset.py),
POSTs each to local /api/chat, applies rule scorers (evals.travel) to the
observed tool calls + answer, writes pam/evals/last_run.json.
Real-LLM runs cost time/money: default provider is mock (contract smoke);
pass --provider gemini for a true experiment (backend must be live on :8101).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

_env = ROOT / "backend" / ".env"
if _env.exists():
    for line in _env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

API = os.getenv("NEXT_PUBLIC_PAM_API", "http://127.0.0.1:8101")
TOKEN = os.getenv("PAM_TOKEN", "")


def post_chat(message: str, thread_id: str, provider: str) -> dict:
    req = urllib.request.Request(
        f"{API}/api/chat",
        data=json.dumps({"message": message, "thread_id": thread_id,
                         "provider": provider}).encode(),
        headers={"Content-Type": "application/json", "X-PAM-Token": TOKEN})
    events = []
    with urllib.request.urlopen(req, timeout=300) as r:
        buf = ""
        while True:
            chunk = r.read(4096)
            if not chunk:
                break
            buf += chunk.decode("utf-8", "replace")
            while "\n\n" in buf:
                frame, buf = buf.split("\n\n", 1)
                if frame.startswith("data: "):
                    try:
                        events.append(json.loads(frame[6:]))
                    except Exception:
                        pass
    return {"events": events}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()

    from langfuse import Langfuse
    from evals import travel as tv

    lf = Langfuse(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
        host=os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL")
        or "https://cloud.langfuse.com",
    )
    ds = lf.get_dataset("trippilot-v1")
    items = list(ds.items)[:args.limit]
    print(f"dataset trippilot-v1: {len(items)} items, provider={args.provider}")

    scorers = {"budget_ok": tv.budget_ok, "weather_used": tv.weather_used,
               "days_match": tv.days_match, "has_two_sources": tv.has_two_sources,
               "action_correct": tv.action_correct}
    rows = []
    for i, item in enumerate(items):
        msg = (item.input or {}).get("message", "")
        tid = f"exp-{int(time.time())}-{i}"
        try:
            out = post_chat(msg, tid, args.provider)
        except Exception as e:
            print(f"[{i}] ERROR {msg[:40]}: {e}")
            continue
        tools, texts, done = [], [], {}
        for ev in out["events"]:
            if ev.get("type") == "tool_call_end":
                tools.append({"tool": ev.get("tool"), "args": {},
                              "result": ev.get("result"), "error": None})
            elif ev.get("type") == "text_delta":
                texts.append(str(ev.get("content", "")))
            elif ev.get("type") == "done":
                done = ev
        trace = {"input": msg, "output": "".join(texts), "tools": tools,
                 "status": done.get("status"),
                 "latency_ms": done.get("latency_ms", 0),
                 "eval": {"tool_success": True, "tool_count": len(tools), "scores": {}}}
        scores = {k: round(float(fn(trace)), 3) for k, fn in scorers.items()}
        rows.append({"message": msg, "status": done.get("status"),
                     "tools": [t["tool"] for t in tools], "scores": scores})
        print(f"[{i}] {done.get('status')} tools={len(tools)} scores={scores} :: {msg[:44]}")
    # Averages cover COMPLETE runs only — approval-paused runs have no final
    # answer by design and must not read as "degraded".
    done_rows = [r for r in rows if r.get("status") == "complete"]
    avg = {k: round(sum(r["scores"][k] for r in done_rows) / max(1, len(done_rows)), 3)
           for k in scorers}
    print(f"AVG over {len(done_rows)}/{len(rows)} complete runs:", avg)
    dest = ROOT / "evals" / "last_run.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps({"provider": args.provider, "avg": avg,
                                "rows": rows}, indent=1))
    print(f"wrote {dest}")


if __name__ == "__main__":
    main()
