---
name: family-trip
description: Plan a trip for a family with young children or elderly parents. Use when the user mentions kids, toddlers, parents, grandparents, a pram, or limited walking.
metadata:
  domain: travel
---
# Family trip

## When to use
The group includes children under 12, people over 65, or anyone who can't walk far.

## How to plan
1. Ask (with `ask_user`) only if the ages are unknown and they change the plan: "Kids' ages?" with options like "Under 5", "5-12", "Teens".
2. Keep each day to **2 main stops plus one rest block** (13:00-16:00 indoors or at the hotel).
3. Keep drives between stops under **45 minutes**; check them with `travel_distance` and drop a stop rather than exceed it.
4. Prefer stays with lifts, a ground floor and food on site. Say so in the stay suggestion.
5. Add a budget line for **"kids' extras (snacks, entry, rentals)"**, about 8% of the total.
6. If `weather_forecast` shows heat above 34°C or rain at 40% or more, move outdoor stops to mornings and give an indoor alternative.

## Answer
Use the normal day-by-day style. Put one line under each day: "Pace: easy / moderate", and note the nearest hospital or clinic area once for the whole trip if `nearby_places` returns one.
