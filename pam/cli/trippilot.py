#!/usr/bin/env python3
"""TripPilot CLI: interactive chat or headless runs against the TripPilot backend.

    trippilot                              interactive chat (new thread)
    trippilot --continue                   continue the last chat
    trippilot --resume t_ab12cd            continue a specific chat
    trippilot -p "Plan 3 days in Goa"      headless: print the answer and exit
    trippilot -p "…" --output-format json          final result as one JSON object
    trippilot -p "…" --output-format stream-json   every event as one JSON line
    trippilot --list                       recent chats
    trippilot skills|mcp|hooks|tools|permissions|memory|schedules|prompt|instructions|settings|session|doctor …  manage (see manage.py)
    trippilot --resume t_ab12cd --decide approve   answer a paused approval

Same backend, sessions, commands (/help /cost /compact /clear /skills) and
approvals as the web UI. Stdlib only. The token comes from PAM_TOKEN or
pam/backend/.env and is never printed.

Headless runs never approve an action on their own. When a run pauses for an
approval or a question, the CLI prints it and exits (code 3 = approval needed,
4 = question asked). Answer a question with `trippilot --resume <thread> -p "<answer>"`;
decide an approval with `trippilot --resume <thread> --decide approve|reject`, or
pass --on-approval approve|reject to decide in advance.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.getenv("TRIPPILOT_HOME", Path.home() / ".trippilot"))
EXIT_OK, EXIT_ERROR, EXIT_APPROVAL, EXIT_QUESTION = 0, 1, 3, 4


# ------------------------------------------------------------------ config
def load_token() -> str:
    tok = os.getenv("PAM_TOKEN", "").strip()
    if tok:
        return tok
    env = ROOT / "backend" / ".env"
    try:
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "PAM_TOKEN":
                return v.strip().strip("'\"")
    except OSError:
        pass
    return ""


def last_thread() -> Optional[str]:
    try:
        return (STATE / "last_thread").read_text().strip() or None
    except OSError:
        return None


def remember_thread(tid: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "last_thread").write_text(tid)
    except OSError:
        pass


# ------------------------------------------------------------------ transport
class Client:
    def __init__(self, base: str, token: str, provider: Optional[str], model: Optional[str]):
        self.base, self.token, self.provider, self.model = base.rstrip("/"), token, provider, model

    def _req(self, path: str, body: Optional[Dict[str, Any]] = None) -> urllib.request.Request:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-PAM-Token", self.token)
        return req

    def get(self, path: str) -> Any:
        with urllib.request.urlopen(self._req(path), timeout=15) as r:
            return json.loads(r.read().decode())

    def patch(self, path: str, body: Dict[str, Any]) -> Any:
        req = self._req(path, body)
        req.method = "PATCH"
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())

    def stream(self, path: str, body: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        if self.provider:
            body = {**body, "provider": self.provider, "model": self.model}
        with urllib.request.urlopen(self._req(path, body), timeout=600) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if line.startswith("data: "):
                    try:
                        ev = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
                    if ev.get("type") == "model_switch":  # /model: later turns use it
                        self.provider, self.model = ev.get("provider"), ev.get("model")
                    if ev.get("type") == "artifact" and str(ev.get("url", "")).startswith("/"):
                        ev["url"] = self.base + ev["url"]
                    yield ev

    def chat(self, thread: str, message: str) -> Iterator[Dict[str, Any]]:
        return self.stream("/api/chat", {"message": message, "thread_id": thread})

    def resume(self, thread: str, decisions: List[Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
        return self.stream("/api/chat/resume", {"thread_id": thread, "decisions": decisions})


# ------------------------------------------------------------------ one turn
class Turn:
    """Collects one turn's events; `render` (optional) prints them as they arrive."""

    def __init__(self, render: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.render = render
        self.text, self.events = "", []
        self.status, self.trace_id, self.usage, self.langfuse_url = "", "", {}, ""
        self.approvals: List[Dict[str, Any]] = []
        self.question: Optional[Dict[str, Any]] = None
        self.notices: List[str] = []
        self.errors: List[str] = []

    def feed(self, ev: Dict[str, Any]) -> None:
        self.events.append(ev)
        t = ev.get("type")
        if t == "text_delta":
            self.text += str(ev.get("content", ""))
        elif t == "approval_required":
            self.approvals.append(ev)
        elif t == "ask_user":
            self.question = ev
        elif t in ("notice", "guardrail") and ev.get("message"):
            self.notices.append(str(ev["message"]))
        elif t == "tool_call_error" and ev.get("tool") == "agent":
            self.errors.append(str(ev.get("error", "")))
        elif t == "done":
            self.status = str(ev.get("status") or "complete")
            self.trace_id = str(ev.get("trace_id") or self.trace_id)
            self.usage = ev.get("usage") or self.usage
            self.langfuse_url = str(ev.get("langfuse_url") or self.langfuse_url)
        if self.render:
            self.render(ev)

    def run(self, events: Iterator[Dict[str, Any]]) -> "Turn":
        for ev in events:
            self.feed(ev)
        return self

    def result(self, thread: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {"thread_id": thread, "status": self.status or "error", "result": self.text,
                               "trace_id": self.trace_id, "usage": self.usage}
        if self.langfuse_url:
            out["langfuse_url"] = self.langfuse_url
        if self.notices:
            out["notices"] = self.notices
        if self.errors:
            out["errors"] = self.errors
        if self.approvals:
            out["pending_approvals"] = [{"tool": a.get("tool"), "args": a.get("args"),
                                         "description": a.get("description")} for a in self.approvals]
        if self.question:
            out["question"] = {"question": self.question.get("question"), "options": self.question.get("options")}
        return out


# ------------------------------------------------------------------ rendering
def _isatty() -> bool:
    return sys.stdout.isatty() and not os.getenv("NO_COLOR")


def style(s: str, code: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _isatty() else s


def live_renderer(out=None) -> Callable[[Dict[str, Any]], None]:
    """Text streams inline; each tool / sub-agent is one dim line above it."""
    out = out or sys.stdout
    state = {"text": False}

    def line(s: str) -> None:
        if state["text"]:
            out.write("\n")
            state["text"] = False
        out.write(s + "\n")
        out.flush()

    def render(ev: Dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "text_delta":
            out.write(str(ev.get("content", "")))
            out.flush()
            state["text"] = True
        elif t == "tool_call_start" and ev.get("tool") not in ("write_todos", "ask_user", "task"):
            args = ev.get("args") or {}
            brief = ", ".join(f"{k}={str(v)[:30]}" for k, v in list(args.items())[:3]) if isinstance(args, dict) else ""
            line(style(f"  · {ev.get('tool')}({brief})", "2"))
        elif t == "subagent_start":
            line(style(f"  ↳ {ev.get('agent')}: {str(ev.get('task', ''))[:70]}", "2"))
        elif t == "tool_call_error" and ev.get("tool") != "agent":
            line(style(f"  ! {ev.get('tool')}: {str(ev.get('error', ''))[:100]}", "33"))
        elif t == "tool_call_error":
            line(style(f"! {ev.get('error', '')}", "31"))
        elif t in ("notice", "guardrail") and ev.get("message"):
            line(style(f"ℹ {ev['message']}", "33"))
        elif t == "artifact" and ev.get("url"):
            line(style(f"  ⇩ {ev.get('name') or ev.get('kind')}: {ev['url']}", "36"))
        elif t == "todo_update":
            todos = ev.get("todos") or []
            done = sum(1 for x in todos if (x or {}).get("status") == "completed")
            line(style(f"  ☐ plan: {done}/{len(todos)} steps done", "2"))
        elif t == "done":
            if state["text"]:
                out.write("\n")
                state["text"] = False
            out.flush()

    return render


def print_approval(a: Dict[str, Any], out=None) -> None:
    out = out or sys.stdout
    out.write(style(f"\nApproval needed: {a.get('description') or a.get('tool')}\n", "1;33"))
    out.write(f"  {a.get('tool')} {json.dumps(a.get('args') or {}, ensure_ascii=False)}\n")


def print_question(q: Dict[str, Any], out=None) -> None:
    out = out or sys.stdout
    out.write(style(f"\n{q.get('question')}\n", "1"))
    for i, o in enumerate(q.get("options") or [], 1):
        out.write(f"  {i}. {o}\n")


# ------------------------------------------------------------------ headless
def headless(client: Client, thread: str, prompt: str, fmt: str, on_approval: str) -> int:
    render = live_renderer() if fmt == "text" else None
    if fmt == "stream-json":
        render = lambda ev: (sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n"), sys.stdout.flush())  # noqa: E731
    turn = Turn(render).run(client.chat(thread, prompt))
    while turn.approvals and on_approval in ("approve", "reject"):
        decisions = [{"type": on_approval, **({"message": "Rejected by CLI policy"} if on_approval == "reject" else {})}
                     for _ in turn.approvals]
        nxt = Turn(render).run(client.resume(thread, decisions))
        nxt.text = turn.text + ("\n" if turn.text and nxt.text else "") + nxt.text
        turn = nxt
    remember_thread(thread)
    if fmt == "json":
        sys.stdout.write(json.dumps(turn.result(thread), ensure_ascii=False) + "\n")
    elif fmt == "text":
        for a in turn.approvals:
            print_approval(a)
        if turn.question:
            print_question(turn.question)
        if turn.approvals:
            sys.stdout.write(style(f"\nDecide with: trippilot --resume {thread} --decide approve|reject\n", "2"))
        elif turn.question:
            sys.stdout.write(style(f"\nAnswer with: trippilot --resume {thread} -p \"<answer>\"\n", "2"))
    if turn.approvals:
        return EXIT_APPROVAL
    if turn.question:
        return EXIT_QUESTION
    return EXIT_OK if turn.status in ("complete", "") and not turn.errors else EXIT_ERROR


def decide(client: Client, thread: str, choice: str, fmt: str) -> int:
    """Approve or reject every action the chat is paused on, then finish the run."""
    q = f"?provider={client.provider}&model={client.model}" if client.provider else ""
    pending = [p for p in client.get(f"/api/threads/{thread}/pending{q}").get("pending", [])
               if p.get("kind") != "ask"]
    if not pending:
        print(f"trippilot: chat {thread} isn't waiting for an approval.", file=sys.stderr)
        return EXIT_ERROR
    decisions = [{"type": choice, **({"message": "Rejected from the CLI"} if choice == "reject" else {})}
                 for _ in pending]
    render = live_renderer() if fmt == "text" else None
    turn = Turn(render).run(client.resume(thread, decisions))
    remember_thread(thread)
    if fmt == "json":
        sys.stdout.write(json.dumps(turn.result(thread), ensure_ascii=False) + "\n")
    if turn.approvals:
        return EXIT_APPROVAL
    if turn.question:
        return EXIT_QUESTION
    return EXIT_OK if turn.status in ("complete", "") and not turn.errors else EXIT_ERROR


# ------------------------------------------------------------------ interactive
def ask_approval(a: Dict[str, Any]) -> Dict[str, Any]:
    print_approval(a)
    while True:
        ans = input("  [a]pprove / approve [always] / [e]dit / [r]eject? ").strip().lower()
        if ans in ("a", "approve", "y", "yes"):
            return {"type": "approve"}
        if ans in ("always", "aa"):
            return {"type": "approve", "always": True}
        if ans in ("r", "reject", "n", "no"):
            return {"type": "reject", "message": input("  Reason (optional): ").strip()}
        if ans in ("e", "edit"):
            raw = input("  New args as JSON: ").strip()
            try:
                return {"type": "edit", "edited_action": {"name": a.get("tool"), "args": json.loads(raw)}}
            except json.JSONDecodeError:
                print("  That isn't valid JSON. Try again.")


def interactive(client: Client, thread: str) -> int:
    print(style("TripPilot", "1") + style(f"  chat {thread} · /help for commands · Ctrl-D to quit", "2"))
    try:
        import readline  # noqa: F401  (line editing + history)
    except ImportError:
        pass
    pending_options: List[str] = []
    while True:
        try:
            msg = input(style("\n› ", "1;36")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            remember_thread(thread)
            return EXIT_OK
        if not msg:
            continue
        if msg in ("/exit", "/quit"):
            remember_thread(thread)
            return EXIT_OK
        if pending_options and msg.isdigit() and 1 <= int(msg) <= len(pending_options):
            msg = pending_options[int(msg) - 1]
        pending_options = []
        try:
            turn = Turn(live_renderer()).run(client.chat(thread, msg))
            while turn.approvals:
                decisions = [ask_approval(a) for a in turn.approvals]
                turn = Turn(live_renderer()).run(client.resume(thread, decisions))
        except KeyboardInterrupt:
            print(style("\n(stopped)", "2"))
            continue
        except urllib.error.URLError as e:
            print(style(f"Can't reach the backend at {client.base} ({e.reason}). Is it running?", "31"))
            continue
        if turn.question:
            print_question(turn.question)
            pending_options = [str(o) for o in turn.question.get("options") or []]
            if pending_options:
                print(style("  (type a number or your own answer)", "2"))
        remember_thread(thread)


# ------------------------------------------------------------------ main
def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import manage
    if argv and argv[0] in manage.AREAS:  # trippilot skills|mcp|hooks|permissions|memory|schedules|doctor …
        api = next((argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "--api"), None)
        if api:
            i = argv.index("--api")
            argv = argv[:i] + argv[i + 2:]
        return manage.run(argv, api or os.getenv("TRIPPILOT_API", "http://127.0.0.1:8101"), load_token())
    ap = argparse.ArgumentParser(prog="trippilot", description="TripPilot travel agent (CLI)",
                                 epilog="Manage extensions: trippilot skills|mcp|hooks|permissions|memory|"
                                        "schedules|doctor --help")
    ap.add_argument("-p", "--print", dest="prompt", help="headless: run one prompt and exit")
    ap.add_argument("--output-format", choices=["text", "json", "stream-json"], default="text")
    ap.add_argument("-c", "--continue", dest="cont", action="store_true", help="continue the last chat")
    ap.add_argument("-r", "--resume", metavar="THREAD", help="continue a chat by id")
    ap.add_argument("--model", metavar="PROVIDER/MODEL", help="e.g. gemini/gemini-3.5-flash-lite")
    ap.add_argument("--mode", choices=["default", "accept-writes", "plan", "autonomous"],
                    help="permission mode for this chat (default: settings.json's defaultMode)")
    ap.add_argument("--on-approval", choices=["stop", "approve", "reject"], default="stop",
                    help="headless only: what to do when an action needs approval (default: stop)")
    ap.add_argument("--decide", choices=["approve", "reject"],
                    help="approve or reject the actions a paused chat is waiting on (with --resume/--continue)")
    ap.add_argument("--list", action="store_true", help="list recent chats")
    ap.add_argument("--api", default=os.getenv("TRIPPILOT_API", "http://127.0.0.1:8101"))
    a = ap.parse_args(argv)

    provider = model = None
    if a.model:
        provider, _, model = a.model.partition("/")
    client = Client(a.api, load_token(), provider, model or None)

    try:
        if a.list:
            for t in client.get("/api/threads")[:20]:
                print(f"{t['thread_id']:<14} {t.get('last_at', '')[:16]:<17} {t.get('title', '')}")
            return EXIT_OK
        thread = a.resume or (last_thread() if a.cont else None) or "t_" + secrets.token_hex(3)
        if a.decide:
            if not (a.resume or a.cont):
                print("trippilot: --decide needs --resume <thread> or --continue.", file=sys.stderr)
                return EXIT_ERROR
            return decide(client, thread, a.decide, a.output_format)
        if a.mode:
            try:
                client.patch(f"/api/threads/{thread}", {"mode": a.mode})
            except urllib.error.HTTPError as e:
                print(f"trippilot: {json.loads(e.read().decode() or '{}').get('error', e)}", file=sys.stderr)
                return EXIT_ERROR
        if a.prompt is not None:
            prompt = a.prompt if a.prompt != "-" else sys.stdin.read()
            return headless(client, thread, prompt, a.output_format, a.on_approval)
        return interactive(client, thread)
    except urllib.error.HTTPError as e:
        hint = " Check PAM_TOKEN." if e.code == 401 else ""
        print(f"trippilot: backend returned HTTP {e.code}.{hint}", file=sys.stderr)
    except urllib.error.URLError as e:
        print(f"trippilot: can't reach the backend at {a.api} ({e.reason}). Start it with "
              "`python pam/backend/main.py`.", file=sys.stderr)
    return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
