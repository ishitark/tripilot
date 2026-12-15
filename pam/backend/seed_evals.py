"""Seed Langfuse eval dataset `bloo-golden` (run once, or re-run to refresh).
Usage: /tmp/pamvenv/bin/python pam/backend/seed_evals.py
Then in Langfuse dashboard: Datasets → bloo-golden → run experiments / eval configs.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import _load_dotenv  # noqa: F401  (loads backend/.env into environ)

_load_dotenv()

ITEMS = [
    {"input": "Show my program snapshot",
     "expected": "14 open deals, 6 referrals, $12,400 due, 32 active partners (tool: my_program_snapshot)",
     "meta": {"must_use_tool": "my_program_snapshot", "keywords": ["14", "referrals", "payouts"]}},
    {"input": "what is ssi inc",
     "expected": "Safe Superintelligence Inc (2024, Sutskever) + Strategic Simulations (1979-1994), with Wikipedia sources",
     "meta": {"must_use_tool": "web_lookup", "keywords": ["Safe Superintelligence", "wikipedia"]}},
    {"input": "weather in Pune",
     "expected": "Pune temp in °C + condition + wind (tool: weather)",
     "meta": {"must_use_tool": "weather", "keywords": ["Pune", "°C"]}},
    {"input": "calculate (2500*1.18)/4",
     "expected": "737.5 (tool: calculator)",
     "meta": {"must_use_tool": "calculator", "keywords": ["737.5"]}},
    {"input": "what time is it",
     "expected": "current weekday/date/time (tool: time_now)",
     "meta": {"must_use_tool": "time_now", "keywords": ["2026"]}},
]

if __name__ == "__main__":
    from langfuse import Langfuse
    c = Langfuse(public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
                 secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
                 host=os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"))
    assert c.auth_check(), "Langfuse auth failed — check backend/.env"
    try:
        ds = c.create_dataset(name="bloo-golden",
                              description="Golden Q&A for Bloo agent evals (snapshot, research, weather, calc, time)")
        print("dataset created:", ds.id)
    except Exception as e:
        print("dataset (maybe exists):", str(e)[:120])
        ds = None
    try:
        items = c.get_dataset("bloo-golden").items if hasattr(c.get_dataset("bloo-golden"), "items") else []
    except Exception:
        items = []
    have = set()
    try:
        for it in (items or []):
            have.add(it.input)
    except Exception:
        pass
    added = 0
    for it in ITEMS:
        if it["input"] in have:
            print("skip (exists):", it["input"][:40])
            continue
        c.create_dataset_item(dataset_name="bloo-golden", input=it["input"],
                              expected_output=it["expected"], metadata=it["meta"])
        added += 1
        print("added:", it["input"][:40])
    print(f"done — {added} new items. Dashboard: Datasets → bloo-golden")
