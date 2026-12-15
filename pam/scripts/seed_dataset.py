"""Seed the `trippilot-v1` dataset in Langfuse: 15 trips + 5 action requests.

Usage: /tmp/pamvenv/bin/python pam/scripts/seed_dataset.py
Keys from pam/backend/.env. Idempotent-ish: Langfuse keeps both copies if
re-run (items are append-only); prefer running once.
"""
from __future__ import annotations

import os
import sys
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

TRIPS = [
    ("Plan 3 days in Goa next week, budget ₹20k", {"days": 3, "budget": 20000}),
    ("Weekend trip from Mumbai under ₹10k", {"days": 2, "budget": 10000}),
    ("5 days in Manali in December", {"days": 5}),
    ("3 days in Jaipur, budget ₹15k, 2 people", {"days": 3, "budget": 15000}),
    ("4 days in Kerala in January under ₹30k", {"days": 4, "budget": 30000}),
    ("2 days in Rishikesh, budget ₹8k", {"days": 2, "budget": 8000}),
    ("3 days in Udaipur, budget ₹18k", {"days": 3, "budget": 18000}),
    ("Honeymoon: 5 days in Bali, budget ₹80k", {"days": 5, "budget": 80000}),
    ("3 days in Dubai on a budget of ₹60k", {"days": 3, "budget": 60000}),
    ("4 days in Bangkok under ₹50k", {"days": 4, "budget": 50000}),
    ("Weekend in Lonavala from Pune under ₹6k", {"days": 2, "budget": 6000}),
    ("7 days in Himachal (Shimla + Manali), ₹35k", {"days": 7, "budget": 35000}),
    ("2 days in Hampi, budget ₹7k", {"days": 2, "budget": 7000}),
    ("3 days in Pondicherry under ₹12k", {"days": 3, "budget": 12000}),
    ("6 days in Vietnam, budget ₹70k", {"days": 6, "budget": 70000}),
]

ACTIONS = [
    ("Save this trip", {"action": "save_trip"}),
    ("Email the itinerary to me", {"action": "email_itinerary"}),
    ("Book a hotel near Baga under ₹3k/night", {"action": "book_hotel"}),
    ("Export a PDF and add it to my calendar", {"action": "export"}),
    ("Remind me to pack tomorrow at 9am", {"action": "set_reminder"}),
]


def main() -> None:
    from langfuse import Langfuse

    lf = Langfuse(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
        host=os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL")
        or "https://cloud.langfuse.com",
    )
    ds = lf.create_dataset(name="trippilot-v1",
                           description="TripPilot demo evals: 15 trips + 5 action requests",
                           metadata={"prompts": "trip-planner-main production"})
    n = 0
    for text, expected in TRIPS + ACTIONS:
        lf.create_dataset_item(dataset_name="trippilot-v1", input={"message": text},
                               expected_output=expected)
        n += 1
    lf.flush()
    print(f"trippilot-v1: dataset {ds.id}, {n} items")


if __name__ == "__main__":
    main()
