"""Keep tests out of the real app data: every test session gets its own trips.db,
traces.jsonl, threads.json and runs.log in a temp folder (tests that need their
own DB still monkeypatch DB_PATH per test)."""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="session", autouse=True)
def _isolated_app_data(tmp_path_factory):
    import main
    from tools import db

    root = tmp_path_factory.mktemp("appdata")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(db, "DB_PATH", root / "trips.db")
        db.init_db(root / "trips.db")
        mp.setattr(main, "TRACE_FILE", root / "traces.jsonl")
        mp.setattr(main, "THREADS_FILE", root / "threads.json")
        mp.setattr(main, "RUNS_LOG", root / "runs.log")
        # No test traffic to the real Langfuse project (it was also ~6 s per agent run).
        mp.setattr(main, "_langfuse", None)
        for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
            mp.delenv(k, raising=False)
        # Always-allow grants write permissions.local.json next to the rules file.
        import shutil
        from agent import permissions
        shutil.copy(permissions.default_path(), root / "permissions.json")
        mp.setenv("PAM_PERMISSIONS_FILE", str(root / "permissions.json"))
        mp.setenv("PAM_MEMORY_DIR", str(root / "memories"))
        # Extension files the admin API (CLI) writes: temp copies, never the repo's.
        from agent import hooks as hk
        shutil.copytree(BACKEND / "skills", root / "skills")
        shutil.copy(BACKEND / "hooks" / "hooks.json", root / "hooks.json")
        mp.setenv("PAM_SKILLS_DIR", str(root / "skills"))
        mp.setenv("PAM_HOOKS_FILE", str(root / "hooks.json"))
        mp.setenv("PAM_MCP_FILE", str(root / "mcp.json"))
        mp.setenv("PAM_PROMPTS_DIR", str(root / "prompts"))
        mp.setenv("PAM_TOOLS_FILE", str(root / "tools.json"))
        mp.setenv("PAM_AGENTS_DIR", str(root / "agents"))
        mp.setenv("PAM_HTTP_TOOLS_DIR", str(root / "http_tools"))
        shutil.copy(BACKEND / "memory" / "AGENTS.md", root / "AGENTS.md")
        mp.setenv("PAM_INSTRUCTIONS_FILE", str(root / "AGENTS.md"))
        shutil.copy(BACKEND / "settings.json", root / "settings.json")
        mp.setenv("PAM_SETTINGS_FILE", str(root / "settings.json"))
        mp.setenv("PAM_SNAPSHOT_DIR", str(root / "snapshots"))
        from agent import settings as st
        st.reload()
        hk.reload_config()
        permissions.reload_policy()
        yield root
    from agent import permissions
    permissions.reload_policy()


@pytest.fixture(scope="session")
def api(_isolated_app_data):
    """The real backend on a free local port (one per session: the MCP session
    manager can only start once per process)."""
    import socket
    import threading
    import time
    import uvicorn
    import main
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    th.join(timeout=5)
