---
name: budget-weekend
description: Plan a short (1-3 day) trip on a tight budget, usually from a home city. Use for "weekend getaway", "under ₹10k", "cheap trip", or student and backpacker requests.
metadata:
  domain: travel
---
# Budget weekend

## When to use
The trip is 3 days or less and the budget is about ₹5,000 per person per day or less.

## How to plan
1. If the starting city is unknown, ask once with `ask_user`.
2. Pick destinations reachable in **5 hours or less** by train or bus; check with `travel_distance`.
3. Use the cost guide in `references/costs.md` (read it with `read_file` at `/skills/budget-weekend/references/costs.md`) to build `budget_calc` items.
4. Prefer free or cheap stops: beaches, forts, temples, viewpoints, markets.
5. Always leave a 10% buffer and say the total per person.

## Answer
Lead with the per-person total and how to get there. Keep it to the days asked for.
