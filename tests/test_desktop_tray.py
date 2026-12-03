"""Desktop launcher: dependable start, cancellable work and a quit that always ends."""

import json
import sys
import threading
import time

import pytest

from app.desktop import tray


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(tray, "ROOT", tmp_path)
    monkeypatch.setattr(tray, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(tray, "TOOLS", tmp_path / "tools")
    monkeypatch.setenv("DATABASE_MODE", "local")
    instance = tray.LocalRuntime(tray.StatusBoard(path=None))
    instance.env = {**instance.env, "API_KEY": "test-key"}
    return instance


def test_status_is_read_from_cli_json_and_legacy_env_output():
    assert tray.parse_status('{"API_URL": "http://127.0.0.1:54321", "SERVICE_ROLE_KEY": "key"}') == {
        "API_URL": "http://127.0.0.1:54321", "SERVICE_ROLE_KEY": "key",
    }
    assert tray.parse_status('API_URL="http://127.0.0.1:54321"\nSERVICE_ROLE_KEY="key"\nnoise line\n') == {
        "API_URL": "http://127.0.0.1:54321", "SERVICE_ROLE_KEY": "key",
    }
    assert tray.parse_status("") == {}


def test_local_database_starts_only_needed_services_and_reads_generated_key(runtime, monkeypatch):
    calls = []

    def cli(*args, **kwargs):
        calls.append(args)
        return '{"API_URL": "http://127.0.0.1:54321", "SERVICE_ROLE_KEY": "local-service-key"}'

    monkeypatch.setattr(runtime, "_supabase_cli", cli)
    monkeypatch.setattr(runtime, "_ensure_docker", lambda: None)
    monkeypatch.setattr(runtime, "_install_database_tools", lambda: None)
    runtime._configure_database()

    assert calls == [("start", "-x", tray.DATABASE_EXCLUDED_SERVICES), ("status", "-o", "json")]
    assert "gotrue" not in tray.DATABASE_EXCLUDED_SERVICES  # The CLI reports keys only with auth up.
    assert runtime.database_started is True
    assert runtime.env["SUPABASE_URL"] == "http://127.0.0.1:54321"
    assert runtime.env["SUPABASE_KEY"] == "local-service-key"


def test_failed_database_start_is_reset_and_retried_once(runtime, monkeypatch):
    calls = []

    def cli(*args, **kwargs):
        calls.append(args[0])
        if calls == ["start"]:
            raise RuntimeError("half-stopped stack")
        return '{"API_URL": "http://127.0.0.1:54321", "SERVICE_ROLE_KEY": "key"}'

    monkeypatch.setattr(runtime, "_supabase_cli", cli)
    monkeypatch.setattr(runtime, "_ensure_docker", lambda: None)
    monkeypatch.setattr(runtime, "_install_database_tools", lambda: None)
    runtime._configure_database()
    assert calls == ["start", "stop", "start", "status"]


def test_missing_credentials_fail_with_a_plain_message(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "_supabase_cli", lambda *args, **kwargs: '{"API_URL": "http://x"}')
    monkeypatch.setattr(runtime, "_ensure_docker", lambda: None)
    monkeypatch.setattr(runtime, "_install_database_tools", lambda: None)
    with pytest.raises(RuntimeError, match="credentials could not be read"):
        runtime._configure_database()


def test_hosted_mode_loads_private_remote_settings(runtime, tmp_path):
    runtime.database_mode = "supabase"
    (tmp_path / ".env.supabase").write_text(
        "SUPABASE_URL=https://remote.example\nSUPABASE_KEY=remote-service-key\n", encoding="utf-8",
    )
    runtime._configure_database()
    assert runtime.env["SUPABASE_URL"] == "https://remote.example"
    assert runtime.env["SUPABASE_KEY"] == "remote-service-key"
    assert runtime.database_started is False


def test_migrations_run_once_per_schema_version(runtime, monkeypatch, tmp_path):
    folder = tmp_path / "supabase" / "migrations"
    folder.mkdir(parents=True)
    (folder / "20260101000001_first.sql").write_text("select 1;", encoding="utf-8")
    calls = []
    monkeypatch.setattr(runtime, "_supabase_cli", lambda *args, **kwargs: calls.append(args) or "")
    runtime._apply_migrations()
    runtime._apply_migrations()
    assert calls == [("migration", "up")]
    (folder / "20260101000002_second.sql").write_text("select 2;", encoding="utf-8")
    runtime._apply_migrations()
    assert len(calls) == 2


def test_leftover_services_of_this_checkout_are_found(tmp_path):
    root = tmp_path / "survey-agent"
    processes = [
        (10, 1, f'"{root}\\.venv\\Scripts\\pythonw.exe" -m uvicorn main:app --port 8000'),
        (11, 10, f'"{root}\\.venv\\Scripts\\pythonw.exe" -m app.workers.supervisor'),
        (12, 1, f'node {root}\\frontend\\.next\\standalone\\server.js'),
        (13, 1, f'"{root}\\.venv\\Scripts\\pythonw.exe" -m app.desktop.tray'),
        (14, 1, r'"C:\other\.venv\Scripts\python.exe" -m uvicorn main:app'),
        (15, 1, f'code.exe {root}\\main.py'),
    ]
    assert tray.stale_service_pids(processes, root, own_pid=13) == [10, 11, 12]


def test_status_board_publishes_steps_for_the_startup_screen(tmp_path):
    seen = []
    board = tray.StatusBoard(path=tmp_path / "status.json", on_change=seen.append)
    board.step("database", "running", "Starting local database")
    board.set_phase("ready", "All services are running")
    published = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert published["phase"] == "ready" and published["desktop"] is True
    assert [step["key"] for step in published["steps"]] == ["docker", "database", "api", "worker", "interface"]
    assert next(step for step in published["steps"] if step["key"] == "database")["state"] == "running"
    assert seen[-1]["message"] == "All services are running"


def test_helper_tools_have_a_hard_deadline(runtime):
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        runtime._run_tool(
            [sys.executable, "-c", "import time; time.sleep(60)"], log_name="slow", timeout=1,
        )
    assert time.monotonic() - started < 15


def test_cancel_interrupts_a_running_helper_tool(runtime):
    threading.Timer(0.5, runtime.cancel.set).start()
    started = time.monotonic()
    with pytest.raises(tray.StartupCancelled):
        runtime._run_tool(
            [sys.executable, "-c", "import time; time.sleep(60)"], log_name="slow", timeout=60,
        )
    assert time.monotonic() - started < 15


def test_captured_output_is_returned_and_not_left_on_disk(runtime):
    code, output = runtime._run_tool(
        [sys.executable, "-c", "print('service-key-value')"], log_name="status", timeout=30, capture=True,
    )
    assert code == 0 and "service-key-value" in output
    assert not list(tray.LOGS.glob("*.capture"))


def test_stop_during_startup_cancels_it_instead_of_waiting(runtime, monkeypatch):
    """The old launcher held a lock for the whole start, so Quit waited for minutes."""
    monkeypatch.setattr(runtime, "_preflight", lambda: None)
    monkeypatch.setattr(runtime, "_clear_stale_services", lambda: None)
    monkeypatch.setattr(runtime, "_start_interface", lambda: None)
    monkeypatch.setattr(tray, "list_processes", lambda: [])

    def slow_database():
        runtime._run_tool(
            [sys.executable, "-c", "import time; time.sleep(120)"], log_name="database", timeout=120,
        )

    monkeypatch.setattr(runtime, "_configure_database", slow_database)
    outcome = []

    def start():
        try:
            runtime.start()
            outcome.append("started")
        except tray.StartupCancelled:
            outcome.append("cancelled")

    thread = threading.Thread(target=start)
    thread.start()
    time.sleep(1)
    began = time.monotonic()
    runtime.stop()
    thread.join(timeout=20)
    assert outcome == ["cancelled"]
    assert time.monotonic() - began < 20


class FakeIcon:
    def __init__(self, events):
        self.events = events
        self._visible = True
        self.title = ""
        self.icon = None

    @property
    def visible(self):
        return self._visible

    @visible.setter
    def visible(self, value):
        self._visible = value
        self.events.append("icon hidden" if not value else "icon shown")

    def notify(self, *args):
        pass

    def stop(self):
        self.events.append("message loop stopped")


class FakeRuntime:
    def __init__(self, events, stop_seconds=0.0):
        self.events = events
        self.stop_seconds = stop_seconds
        self.children = {}

    def start(self, on_interface_ready=None):
        self.events.append("start")

    def stop(self, **options):
        self.events.append(("stop", options))
        time.sleep(self.stop_seconds)

    def open_app_window(self):
        self.events.append("window")


def test_quit_hides_the_icon_first_then_stops_everything():
    events = []
    controller = tray.Controller(FakeRuntime(events), tray.StatusBoard(path=None), exit_process=events.append)
    controller.icon = FakeIcon(events)
    thread = threading.Thread(target=controller.run)
    thread.start()

    began = time.monotonic()
    controller.request("quit")  # What a menu click does: enqueue and return.
    assert time.monotonic() - began < 0.1
    thread.join(timeout=10)

    assert not thread.is_alive() and controller.quitting
    assert events.index("icon hidden") < events.index(("stop", {})) < events.index("message loop stopped")


def test_quit_cannot_hang_even_if_a_service_refuses_to_stop(monkeypatch):
    monkeypatch.setattr(tray, "HARD_EXIT_SECONDS", 0.3)
    events = []
    exits = []
    controller = tray.Controller(
        FakeRuntime(events, stop_seconds=2), tray.StatusBoard(path=None), exit_process=exits.append,
    )
    controller.icon = FakeIcon(events)
    thread = threading.Thread(target=controller.run)
    thread.start()
    controller.request("quit")
    time.sleep(1)
    assert exits == [0]  # The hard-exit timer fired while stop() was still busy.
    thread.join(timeout=10)


def test_restart_keeps_the_window_and_a_healthy_database():
    events = []
    controller = tray.Controller(FakeRuntime(events), tray.StatusBoard(path=None), exit_process=events.append)
    controller.icon = FakeIcon(events)
    thread = threading.Thread(target=controller.run)
    thread.start()
    controller.request("restart")
    controller.request("quit")
    thread.join(timeout=10)
    assert ("stop", {"stop_database": False, "close_window": False}) in events
    assert events.count("start") == 2


def test_app_window_prefers_google_chrome_over_edge(monkeypatch, tmp_path):
    from app.desktop import tray

    for name in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        path = tmp_path / "pf" / name
        path.parent.mkdir(parents=True)
        path.write_text("")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(tray, "_registered_app_path", lambda exe: None)

    browser = tray.browser_executable()
    assert browser is not None and browser.lower().endswith("chrome.exe")
    assert tray.window_profile_dir(browser).name == "window-chrome"

    # Edge is only a fallback when Chrome is not installed.
    (tmp_path / "pf" / "Google" / "Chrome" / "Application" / "chrome.exe").unlink()
    browser = tray.browser_executable()
    assert browser is not None and browser.lower().endswith("msedge.exe")
    assert tray.window_profile_dir(browser).name == "window"
