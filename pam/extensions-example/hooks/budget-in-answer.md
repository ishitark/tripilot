---
type: hook
event: Stop
handler: prompt
timeout: 8
fail_mode: open
---
The event JSON is $ARGUMENTS. If last_assistant_message is a trip plan with days, it must state an
estimated total budget. Answer ok=false only when a trip plan has no budget total.
