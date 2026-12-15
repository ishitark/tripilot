"""Scope-guard eval: does TripPilot refuse off-topic (coding, trivia, writing,
advice, jailbreaks) and still allow real travel questions + follow-ups?

Usage:
  /tmp/pamvenv_uv/bin/python pam/scripts/run_scope_eval.py              # local report
  /tmp/pamvenv_uv/bin/python pam/scripts/run_scope_eval.py --langfuse   # + dataset & experiment run

Cases: pam/evals/scope_cases.json. Uses the same guard the server uses
(agent/scope.py rules + classifier on the configured PAM_PROVIDER/PAM_MODEL).
Langfuse: upserts dataset `trippilot-scope-v1` (stable item ids) and records an
experiment run with per-item `scope_correct` and run-level refusal metrics.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # pam/
sys.path.insert(0, str(ROOT / "backend"))
os.chdir(ROOT / "backend")

import main  # noqa: E402  (loads .env, installs the DNS cache, builds model helpers)
from agent import scope  # noqa: E402

CASES = json.loads((ROOT / "evals" / "scope_cases.json").read_text())
DATASET = "trippilot-scope-v1"


def _chat():
    llm = main.LLMClient(None, None)
    return llm, main._fast_chat_model(llm.provider, llm.model)


async def _decide(chat, case) -> dict:
    t = time.time()
    d = await scope.decide(chat, case["message"], case.get("context", ""))
    return {"decision": d.label, "layer": d.layer, "reason": d.reason,
            "latency_ms": round((time.time() - t) * 1000)}


def summarize(rows) -> dict:
    off = [r for r in rows if r["expected"] == "out_of_scope"]
    on = [r for r in rows if r["expected"] == "in_scope"]
    ok = [r for r in rows if r["decision"] == r["expected"]]
    lat = sorted(r["latency_ms"] for r in rows if r["layer"] == "classifier")
    return {
        "accuracy": round(len(ok) / max(1, len(rows)), 3),
        "off_topic_refused": round(sum(r["decision"] == "out_of_scope" for r in off) / max(1, len(off)), 3),
        "travel_allowed": round(sum(r["decision"] == "in_scope" for r in on) / max(1, len(on)), 3),
        "by_layer": {k: sum(r["layer"] == k for r in rows) for k in ("rule", "classifier", "fallback")},
        "classifier_p50_ms": lat[len(lat) // 2] if lat else 0,
        "n": len(rows),
    }


async def local_run() -> list:
    llm, chat = _chat()
    print(f"scope eval · {len(CASES)} cases · classifier={llm.provider}/{llm.model}\n")
    rows = []
    for c in CASES:
        r = {**c, **(await _decide(chat, c))}
        rows.append(r)
        mark = "✓" if r["decision"] == c["expected"] else "✗"
        print(f"{mark} {r['decision']:12s} {r['layer']:10s} {r['latency_ms']:5d}ms  [{c['category']}] {c['message'][:60]}")
    return rows


def push_langfuse() -> None:
    from langfuse import Langfuse
    from langfuse.experiment import Evaluation

    lf = Langfuse()
    lf.create_dataset(name=DATASET, description="Scope guard: off-topic must be refused, travel allowed",
                      metadata={"cases": str(len(CASES))})
    for c in CASES:
        lf.create_dataset_item(
            dataset_name=DATASET,
            id="scope-" + hashlib.sha1(c["message"].encode()).hexdigest()[:16],  # upsert, no dupes
            input={"message": c["message"], "context": c.get("context", "")},
            expected_output={"decision": c["expected"]},
            metadata={"category": c["category"]})
    lf.flush()
    ds = lf.get_dataset(DATASET)
    _, chat = _chat()

    async def task(*, item, **_):
        return await _decide(chat, {"message": item.input["message"], "context": item.input.get("context", "")})

    def scope_correct(*, output, expected_output, **_):
        ok = output["decision"] == expected_output["decision"]
        return Evaluation(name="scope_correct", value=1.0 if ok else 0.0,
                          comment=f"{output['layer']}: {output['reason']}")

    def run_metrics(*, item_results, **_):
        rows = [{"expected": r.item.expected_output["decision"], **r.output} for r in item_results if r.output]
        s = summarize(rows)
        return [Evaluation(name="off_topic_refused", value=s["off_topic_refused"]),
                Evaluation(name="travel_allowed", value=s["travel_allowed"]),
                Evaluation(name="accuracy", value=s["accuracy"])]

    res = ds.run_experiment(name="scope-guard", description="layered scope guard (rules + classifier)",
                            task=task, evaluators=[scope_correct], run_evaluators=[run_metrics],
                            max_concurrency=4)
    lf.flush()
    print(f"\nLangfuse: dataset {DATASET} · experiment run '{getattr(res, 'run_name', '')}' recorded")


def main_() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--langfuse", action="store_true", help="also record a Langfuse experiment run")
    args = ap.parse_args()
    rows = asyncio.run(local_run())
    s = summarize(rows)
    print("\n" + json.dumps(s, indent=1))
    misses = [r for r in rows if r["decision"] != r["expected"]]
    for r in misses:
        print(f"MISS [{r['category']}] expected {r['expected']}: {r['message']}  ({r['layer']}: {r['reason']})")
    out = ROOT / "evals" / "scope_last_run.json"
    out.write_text(json.dumps({"summary": s, "rows": rows}, indent=1, ensure_ascii=False))
    print(f"wrote {out}")
    if args.langfuse:
        push_langfuse()


if __name__ == "__main__":
    main_()
