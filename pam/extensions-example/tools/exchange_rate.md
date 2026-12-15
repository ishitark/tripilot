---
type: tool
name: exchange_rate
description: Today's exchange rate between two currencies (ECB data). Use to convert trip budgets.
method: GET
url: https://api.frankfurter.app/latest?from={base}&to={target}
params:
  base: {type: string, description: "Currency to convert from, e.g. INR", required: true}
  target: {type: string, description: "Currency to convert to, e.g. EUR", required: true}
risk: read
---
Free, no key. Rates are published once per working day.
