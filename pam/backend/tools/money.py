"""Money: budget math (pure Python). Currency lives in main.py (kept tool)."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from toolbase import register_tool


@register_tool(description="Add up trip costs and check against the budget. items = JSON list of {category,label,amount}. ALWAYS use before presenting any trip budget.")
def budget_calc(items: str, budget: float) -> Dict[str, Any]:
    """Budget check. Example items='[{\"category\":\"stay\",\"label\":\"Hotel x2 nights\",\"amount\":6000}]', budget=20000."""
    try:
        rows = json.loads(items) if isinstance(items, str) else items
        if not isinstance(rows, list):
            return {"error": "items must be a JSON list"}
        cats: Dict[str, float] = {}
        total = 0.0
        for it in rows:
            amt = float(it.get("amount", 0) or 0)
            total += amt
            cats[it.get("category", "misc")] = cats.get(it.get("category", "misc"), 0.0) + amt
        budget = float(budget or 0)
        return {"per_category": {k: round(v, 2) for k, v in cats.items()},
                "grand_total": round(total, 2),
                "budget": budget,
                "within_budget": total <= budget,
                "remaining": round(budget - total, 2)}
    except Exception as e:
        return {"error": f"budget math failed: {e}"}
