"""PollPoint QA Agent desktop launcher.

One tray icon owns the complete local stack: the Docker engine check, the
local database, the API, the automation worker, the interface and the
application window. ``python -m app.desktop.tray`` starts everything;
"Quit PollPoint QA Agent" (or ``python -m app.desktop.tray --quit``) stops everything.

Design rules that keep start and quit dependable:

* Tray menu callbacks never do work. They only queue a request for the
  controller thread, so the Windows message loop can never be blocked.
* Helper tools (Supabase CLI, npm, next build) run without pipes and with a
  hard deadline, and are killed as a process tree when cancelled.
* The launcher places itself in a kill-on-close job object. Whatever happens
  to the launcher, every service it started is terminated by Windows.
* Quit removes the icon first and is backed by a hard-exit timer.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import dotenv_values
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
TOOLS = ROOT / "tools"
LOGS = ROOT / ".local-logs"
ICON_PATH = ROOT / "assets" / "survey-agent.ico"
APP_ICON_PATH = FRONTEND / "src" / "app" / "icon.png"
STATUS_FILE = LOGS / "launcher-status.json"
API_URL = "http://127.0.0.1:8000"
DASHBOARD_URL = "http://127.0.0.1:3000"
WINDOW_TITLE = "PollPoint QA Agent"

# Pinned on purpose. Every Supabase CLI release expects different multi-GB
# Docker images, so "latest" turns an ordinary start into a long download and
# can change command output between two launches.
SUPABASE_CLI_VERSION = "3.1.0"
# The app talks to PostgREST and Realtime through the local gateway only.
# Auth stays enabled because the CLI reports API keys only while it runs.
DATABASE_EXCLUDED_SERVICES = (
    "storage-api,imgproxy,mailpit,postgres-meta,studio,edge-runtime,logflare,vector,supavisor"
)

_INSTANCE_ID = "6bd53c44-7517-40b4-9029-389f29d5b81e"
SINGLE_INSTANCE_MUTEX = rf"Local\SurveyAgentDesktopTray-{_INSTANCE_ID}"
QUIT_EVENT = rf"Local\SurveyAgentDesktopQuit-{_INSTANCE_ID}"
OPEN_EVENT = rf"Local\SurveyAgentDesktopOpen-{_INSTANCE_ID}"
RESTART_EVENT = rf"Local\SurveyAgentDesktopRestart-{_INSTANCE_ID}"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HARD_EXIT_SECONDS = 60
DATABASE_STOP_SECONDS = 45
SERVICE_MARKERS = (
    "uvicorn main:app",
    "app.workers.supervisor",
    "app.workers.scheduler",
    r".next\standalone\server.js",
    r"next\dist\bin\next",
)

logger = logging.getLogger("survey_agent.tray")

STEPS = (
    ("docker", "Docker engine"),
    ("database", "Database"),
    ("api", "API service"),
    ("worker", "Automation worker"),
    ("interface", "Interface"),
)


class StartupCancelled(Exception):
    """Start was interrupted by Quit or Restart."""


def configure_logging() -> None:
    LOGS.mkdir(exist_ok=True)
    handler = RotatingFileHandler(
        LOGS / "tray.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


# --------------------------------------------------------------------------
# Status shared with the tray tooltip and the interface's startup screen
# --------------------------------------------------------------------------


class StatusBoard:
    """Thread-safe startup/health state, published as a small JSON file."""

    def __init__(self, path: Path | None = STATUS_FILE, on_change=None):
        self.path = path
        self.on_change = on_change
        self._lock = threading.Lock()
        self.phase = "starting"
        self.message = ""
        self.error: str | None = None
        self.steps: dict[str, dict] = {}
        self.reset()

    def reset(self, phase: str = "starting", message: str = "Starting PollPoint QA Agent") -> None:
        with self._lock:
            self.phase, self.message, self.error = phase, message, None
            self.steps = {
                key: {"key": key, "label": label, "state": "pending", "detail": ""}
                for key, label in STEPS
            }
        self._publish()

    def step(self, key: str, state: str, detail: str = "") -> None:
        with self._lock:
            self.steps[key].update(state=state, detail=detail)
            if state == "running" and self.phase == "starting":
                self.message = detail or f"Starting {self.steps[key]['label'].lower()}"
        self._publish()

    def set_phase(self, phase: str, message: str, error: str | None = None) -> None:
        with self._lock:
            self.phase, self.message, self.error = phase, message, error
        self._publish()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "desktop": True,
                "phase": self.phase,
                "message": self.message,
                "error": self.error,
                "steps": [dict(step) for step in self.steps.values()],
                "updated_at": time.time(),
            }

    def _publish(self) -> None:
        snapshot = self.snapshot()
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_suffix(".tmp")
                temporary.write_text(json.dumps(snapshot), encoding="utf-8")
                os.replace(temporary, self.path)
            except OSError:
                # A reader may hold the file for an instant; the next update wins.
                pass
        if self.on_change is not None:
            try:
                self.on_change(snapshot)
            except Exception:
                logger.exception("Status listener failed")


# --------------------------------------------------------------------------
# Process helpers
# --------------------------------------------------------------------------


def kill_tree(pid: int) -> None:
    """Terminate a process and everything it started. Never raises."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=15, creationflags=NO_WINDOW,
            )
        else:
            os.kill(pid, 9)
    except (OSError, subprocess.SubprocessError):
        pass


def list_processes() -> list[tuple[int, int, str]]:
    """(pid, parent pid, command line) for every process; empty when unavailable."""
    if os.name != "nt":
        return []
    script = (
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine"
        " | ConvertTo-Json -Compress"
    )
    try:
        output = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, errors="replace", timeout=25,
            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
        ).stdout
        rows = json.loads(output or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    rows = rows if isinstance(rows, list) else [rows]
    return [
        (int(row["ProcessId"]), int(row.get("ParentProcessId") or 0), row.get("CommandLine") or "")
        for row in rows
        if isinstance(row, dict) and row.get("ProcessId")
    ]


def stale_service_pids(
    processes: list[tuple[int, int, str]], root: Path, own_pid: int
) -> list[int]:
    """Services of this checkout left behind by an earlier launcher."""
    root_text = str(root).lower()
    return [
        pid
        for pid, _parent, command in processes
        if pid != own_pid
        and root_text in command.lower()
        and any(marker in command.lower() for marker in SERVICE_MARKERS)
    ]


def parse_status(output: str) -> dict[str, str]:
    """Read ``supabase status`` output as JSON (v3) or KEY=value lines (v2)."""
    text = (output or "").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {str(key): str(value) for key, value in data.items()}
    except ValueError:
        pass
    values = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip().replace("_", "").isalnum():
            values[name.strip()] = value.strip().strip('"')
    return values


def reachable(url: str, timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True  # The service answered; that is what "running" means here.
    except (OSError, urllib.error.URLError, ValueError):
        return False


# --------------------------------------------------------------------------
# Windows integration
# --------------------------------------------------------------------------


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def acquire_single_instance(name: str = SINGLE_INSTANCE_MUTEX) -> int | None:
    """Return a retained Windows mutex handle, or None if another launcher owns it."""
    if os.name != "nt":
        return 1
    from ctypes import wintypes

    kernel32 = _kernel32()
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, True, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def release_single_instance(handle: int | None) -> None:
    if os.name != "nt" or handle in (None, 1):
        return
    from ctypes import wintypes

    kernel32 = _kernel32()
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex(wintypes.HANDLE(handle))
    kernel32.CloseHandle(wintypes.HANDLE(handle))


def signal_event(name: str) -> bool:
    """Set a named event owned by the running launcher. False when none is running."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    kernel32 = _kernel32()
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def listen_for_event(name: str, callback) -> None:
    """Call ``callback`` every time another process signals the named event."""
    if os.name != "nt":
        return
    from ctypes import wintypes

    kernel32 = _kernel32()
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle = kernel32.CreateEventW(None, False, False, name)
    if not handle:
        logger.warning("Could not create launcher event %s", name)
        return

    def wait():
        while kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:
            callback()

    threading.Thread(target=wait, daemon=True, name=f"event-{name[-8:]}").start()


def join_kill_on_close_job() -> int | None:
    """Put this launcher (and therefore every descendant) in a kill-on-close job.

    Windows closes the job handle when the launcher exits for any reason,
    including a crash or "End task", which terminates all services.
    """
    if os.name != "nt":
        return None
    from ctypes import wintypes

    class BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = _kernel32()
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel32.AssignProcessToJobObject(handle, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(handle)
    except OSError:
        # Services are still stopped explicitly on quit; only the crash safety net is lost.
        logger.warning("Could not create the service job object", exc_info=True)
        return None


def focus_app_window(title: str = WINDOW_TITLE) -> bool:
    """Bring an already open application window to the front."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        text = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, text, 256)
        window_class = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, window_class, 128)
        if text.value == title and window_class.value.startswith("Chrome_WidgetWin"):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(callback_type(visit), 0)
    if not found:
        return False
    user32.ShowWindow(found[0], 9)  # SW_RESTORE
    user32.SetForegroundWindow(found[0])
    return True


def _registered_app_path(exe: str) -> Path | None:
    """Where Windows says an application is installed (App Paths registry key)."""
    if os.name != "nt":
        return None
    import winreg

    key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _ = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        if value:
            return Path(str(value).strip('"'))
    return None


def browser_executable() -> str | None:
    """The browser that shows the app in its own window: Google Chrome, else Edge."""
    bases = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    chrome = [Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe" for base in bases if base]
    edge = [Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe" for base in bases if base]
    candidates = [
        *chrome, _registered_app_path("chrome.exe"),
        # Fallback only when Chrome is not installed.
        *edge, _registered_app_path("msedge.exe"),
    ]
    return next((str(path) for path in candidates if path is not None and path.is_file()), None)


def window_profile_dir(browser: str | None = None) -> Path:
    """Separate app-window profile per browser: Chrome and Edge profiles are not interchangeable."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "SurveyAgent" if base else LOGS
    name = Path(browser).stem.lower() if browser else ""
    return root / ("window-chrome" if name == "chrome" else "window")


def message_box(text: str, *, error: bool = True) -> None:
    """Show a top-most message without ever blocking the caller."""

    def show():
        try:
            flags = (0x10 if error else 0x40) | 0x00010000 | 0x00040000  # SETFOREGROUND | TOPMOST
            ctypes.windll.user32.MessageBoxW(None, text, WINDOW_TITLE, flags)
        except Exception:
            pass

    threading.Thread(target=show, daemon=True, name="message-box").start()


def make_icon(size: int = 64, state: str = "ready") -> Image.Image:
    """App mark with a small status light (amber starting, green ready, red error)."""
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 4, fill=(16, 24, 40, 255))
    accent = (99, 132, 255, 255)
    bar = max(3, size // 9)
    left, right = size * 0.26, size * 0.74
    for index, width in enumerate((1.0, 0.72, 0.44)):
        top = size * (0.28 + index * 0.17)
        draw.rounded_rectangle(
            (left, top, left + (right - left) * width, top + bar),
            radius=bar // 2,
            fill=accent if index == 0 else (203, 213, 225, 255),
        )
    light = {
        "ready": (52, 211, 153, 255), "starting": (251, 191, 36, 255),
        "stopping": (148, 163, 184, 255), "error": (248, 113, 113, 255),
    }.get(state, (148, 163, 184, 255))
    radius = size * 0.17
    center = size * 0.77
    draw.ellipse(
        (center - radius, center - radius, center + radius, center + radius),
        fill=light, outline=(16, 24, 40, 255), width=max(2, size // 22),
    )
    return image


def write_icon() -> None:
    ICON_PATH.parent.mkdir(parents=True, exist_ok=True)
    make_icon(256).save(
        ICON_PATH, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)]
    )
    make_icon(256).save(APP_ICON_PATH, format="PNG")


# --------------------------------------------------------------------------
# The local stack
# --------------------------------------------------------------------------


class LocalRuntime:
    """Starts, supervises and stops every local service."""

    def __init__(self, board: StatusBoard | None = None):
        self.board = board or StatusBoard(path=None)
        self.children: dict[str, subprocess.Popen] = {}
        self.window: subprocess.Popen | None = None
        self.cancel = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._tool_lock = threading.Lock()
        self._active_tools: set[subprocess.Popen] = set()
        self.ready = False
        # True from the moment a local database start is attempted, so a Quit
        # during startup still stops whatever part of the stack came up.
        self.database_started = False
        LOGS.mkdir(exist_ok=True)
        config = {key: value for key, value in dotenv_values(ROOT / ".env").items() if value is not None}
        config.update(os.environ)
        self.env = config
        self.database_mode = str(self.env.get("DATABASE_MODE", "local")).strip().lower()
        # The windowless interpreter keeps every Python service off the screen.
        self.python = ROOT / ".venv" / "Scripts" / "pythonw.exe"
        self.node = shutil.which("node.exe") or shutil.which("node")
        self._supervisor: threading.Thread | None = None

    # -- helper tools ------------------------------------------------------

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise StartupCancelled()

    def _run_tool(
        self, command: list[str], *, log_name: str, timeout: float,
        cwd: Path = ROOT, capture: bool = False, cancellable: bool = True,
    ) -> tuple[int, str]:
        """Run a helper to completion. Output goes to a file, never to a pipe a
        grandchild could keep open, and the whole tree dies on timeout/cancel."""
        output_path = LOGS / (f".{log_name}.capture" if capture else f"{log_name}.log")
        with output_path.open("wb" if capture else "ab") as stream:
            process = subprocess.Popen(
                command, cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.DEVNULL if capture else subprocess.STDOUT,
                creationflags=NO_WINDOW,
            )
        with self._tool_lock:
            self._active_tools.add(process)
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    code = process.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    cancelled = cancellable and self.cancel.is_set()
                    if cancelled or time.monotonic() >= deadline:
                        kill_tree(process.pid)
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        if cancelled:
                            raise StartupCancelled() from None
                        raise TimeoutError(f"{log_name} did not finish in {timeout:.0f}s") from None
            text = ""
            if capture:
                text = output_path.read_text(encoding="utf-8", errors="replace")
            return code, text
        finally:
            with self._tool_lock:
                self._active_tools.discard(process)
            if capture:
                try:
                    output_path.unlink()  # May contain the local service key.
                except OSError:
                    pass

    def _supabase_command(self) -> list[str]:
        binary = TOOLS / "node_modules" / "@supabase" / "cli-windows-x64" / "bin" / "supabase.exe"
        if binary.is_file():
            return [str(binary)]
        shim = TOOLS / "node_modules" / "supabase" / "dist" / "supabase.js"
        if shim.is_file() and self.node:
            return [self.node, str(shim)]
        return ["cmd.exe", "/d", "/c", "npx", "--yes", f"supabase@{SUPABASE_CLI_VERSION}"]

    def _supabase_cli(
        self, *args: str, timeout: float = 600, capture: bool = False, cancellable: bool = True,
    ) -> str:
        """Run the pinned Supabase CLI; raises RuntimeError with a plain message."""
        try:
            code, output = self._run_tool(
                [*self._supabase_command(), *args], log_name="database",
                timeout=timeout, capture=capture, cancellable=cancellable,
            )
        except StartupCancelled:
            raise
        except (OSError, TimeoutError) as exc:
            logger.error("Supabase CLI %s failed: %s", args[0], type(exc).__name__)
            raise RuntimeError(
                "The local database did not respond in time. Check Docker Desktop, then use Restart services."
            ) from None
        if code:
            logger.error("Supabase CLI %s exited with code %s", args[0], code)
            raise RuntimeError(
                "The local database could not be started. See .local-logs\\database.log for details."
            )
        return output

    # -- start steps -------------------------------------------------------

    def _install_database_tools(self) -> None:
        """First run only: install the pinned CLI next to the project."""
        if (TOOLS / "node_modules" / "supabase").is_dir() or not (TOOLS / "package.json").is_file():
            return
        self.board.step("database", "running", "Installing database tools (first run only)")
        try:
            self._run_tool(
                ["cmd.exe", "/d", "/c", "npm", "install", "--no-audit", "--no-fund"],
                log_name="database-tools", timeout=600, cwd=TOOLS,
            )
        except (OSError, TimeoutError):
            logger.warning("Database tool install failed; falling back to npx")

    def _docker_ready(self) -> bool:
        try:
            code, _ = self._run_tool(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                log_name="docker", timeout=20, capture=True,
            )
            return code == 0
        except StartupCancelled:
            raise
        except (OSError, TimeoutError):
            return False

    def _ensure_docker(self) -> None:
        self.board.step("docker", "running", "Checking Docker engine")
        if not shutil.which("docker"):
            raise RuntimeError("Docker Desktop is not installed. Install it, then start PollPoint QA Agent again.")
        if self._docker_ready():
            self.board.step("docker", "done", "Running")
            return
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "DockerDesktop" / "Docker Desktop.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Docker" / "Docker" / "Docker Desktop.exe",
        ]
        desktop = next((path for path in candidates if path.is_file()), None)
        if desktop is None:
            raise RuntimeError("Docker Desktop is not running. Start Docker Desktop, then use Restart services.")
        self.board.step("docker", "running", "Starting Docker Desktop")
        logger.info("Docker engine is not running; starting Docker Desktop")
        # Explorer launches it outside this launcher's job, so Quit leaves Docker running.
        subprocess.Popen(["explorer.exe", str(desktop)], creationflags=NO_WINDOW)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            self._check_cancel()
            if self._docker_ready():
                self.board.step("docker", "done", "Running")
                return
            self.cancel.wait(3)
        raise RuntimeError("Docker Desktop did not finish starting. Open Docker Desktop, then use Restart services.")

    def _configure_database(self) -> None:
        if self.database_mode == "supabase":
            self.board.step("docker", "done", "Not needed (hosted database)")
            self.board.step("database", "running", "Connecting to hosted database")
            remote = {
                key: value for key, value in dotenv_values(ROOT / ".env.supabase").items()
                if value is not None
            }
            if not remote.get("SUPABASE_URL") or not remote.get("SUPABASE_KEY"):
                raise RuntimeError("Hosted mode requires URL and key in .env.supabase.")
            self.env.update(remote)
            self.board.step("database", "done", "Hosted")
            return
        if self.database_mode != "local":
            raise RuntimeError("DATABASE_MODE must be 'local' or 'supabase'.")
        self._ensure_docker()
        self._install_database_tools()
        self.board.step("database", "running", "Starting local database")
        self.database_started = True
        try:
            self._supabase_cli("start", "-x", DATABASE_EXCLUDED_SERVICES)
        except RuntimeError:
            # A half-stopped stack (interrupted quit, Docker restart) blocks a
            # plain start. Stop it cleanly and try exactly once more.
            self._check_cancel()
            logger.warning("Database start failed; resetting the local stack and retrying once")
            self.board.step("database", "running", "Recovering local database")
            try:
                self._supabase_cli("stop", timeout=120)
            except RuntimeError:
                pass
            self._supabase_cli("start", "-x", DATABASE_EXCLUDED_SERVICES)
        self._apply_migrations()
        values = parse_status(self._supabase_cli("status", "-o", "json", timeout=60, capture=True))
        if not values.get("API_URL") or not values.get("SERVICE_ROLE_KEY"):
            raise RuntimeError("The local database started, but its API credentials could not be read.")
        self.env["SUPABASE_URL"] = values["API_URL"]
        self.env["SUPABASE_KEY"] = values["SERVICE_ROLE_KEY"]
        self.board.step("database", "done", "Running")

    def _apply_migrations(self) -> None:
        """Apply schema updates shipped with the app; history lives in the database."""
        migrations = sorted(path.name for path in (ROOT / "supabase" / "migrations").glob("*.sql"))
        marker = LOGS / "migrations-applied.txt"
        if not migrations:
            return
        try:
            if marker.read_text(encoding="utf-8").strip() == migrations[-1]:
                return
        except OSError:
            pass
        self.board.step("database", "running", "Applying database updates")
        try:
            self._supabase_cli("migration", "up", timeout=180)
            marker.write_text(migrations[-1], encoding="utf-8")
            logger.info("Database schema is up to date (%s)", migrations[-1])
        except RuntimeError:
            # The app keeps working on the previous schema; newer list details
            # simply stay hidden until the update applies on a later start.
            logger.warning("Database updates could not be applied; continuing with the current schema")

    def _spawn(self, name: str, command: list[str], env: dict[str, str], cwd: Path = ROOT) -> subprocess.Popen:
        for suffix in ("out", "err"):
            path = LOGS / f"{name}.{suffix}.log"
            try:
                if path.is_file() and path.stat().st_size > 5_000_000:
                    os.replace(path, path.with_suffix(".log.1"))
            except OSError:
                pass
        with (LOGS / f"{name}.out.log").open("ab") as out, (LOGS / f"{name}.err.log").open("ab") as err:
            process = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                creationflags=NO_WINDOW,
            )
        self.children[name] = process
        logger.info("Started %s (pid %s)", name, process.pid)
        return process

    def _wait_for(self, url: str, name: str, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._check_cancel()
            if reachable(url):
                return
            process = self.children.get(name)
            if process is not None and process.poll() is not None:
                raise RuntimeError(
                    f"The {name} service stopped during startup. See .local-logs\\{name}.err.log."
                )
            self.cancel.wait(0.4)
        raise RuntimeError(f"The {name} service did not become ready. See .local-logs\\{name}.err.log.")

    def _service_env(self) -> dict[str, str]:
        env = self.env.copy()
        env.update({
            "PYTHONPATH": str(ROOT),
            "PYTHONUTF8": "1",
            "ALLOW_PRIVATE_NETWORK": env.get("ALLOW_PRIVATE_NETWORK", "true"),
            # The API keeps exactly one supervised worker alive.
            "WORKER_AUTOSTART": "true",
            # One worker per desktop: runs it left behind are safe to recover at once.
            "WORKER_RELEASE_STALE_LEASES": "true",
            "API_URL": API_URL,
            "ALLOW_LOCAL_NO_AUTH": "true",
        })
        return env

    def _start_api(self) -> None:
        self.board.step("api", "running", "Starting API service")
        self._spawn("api", [
            str(self.python), "-m", "uvicorn", "main:app",
            "--host", "127.0.0.1", "--port", "8000", "--http", "h11",
        ], self._service_env())
        self._wait_for(f"{API_URL}/health", "api")
        self.board.step("api", "running", "Connecting to database")
        deadline = time.monotonic() + 60
        while not self._api_ready():
            self._check_cancel()
            if time.monotonic() >= deadline:
                raise RuntimeError("The API started but cannot reach the database. Use Restart services.")
            self.cancel.wait(1)
        self.board.step("api", "done", "Running")

    def _api_ready(self) -> bool:
        try:
            with urllib.request.urlopen(f"{API_URL}/ready", timeout=6) as response:
                return response.status == 200
        except (OSError, urllib.error.URLError, ValueError):
            return False

    def _start_worker(self) -> None:
        self.board.step("worker", "running", "Starting automation worker")
        result = self._api_action("start-worker", timeout=30)
        if result.get("status") == "error":
            raise RuntimeError(result.get("message") or "The automation worker could not be started.")
        self.board.step("worker", "done", "Running")

    def _api_action(self, action: str, *, timeout: float = 10) -> dict:
        request = urllib.request.Request(
            f"{API_URL}/system/{action}", data=b"{}", method="POST",
            headers={"x-api-key": self.env.get("API_KEY", ""), "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, ValueError):
            raise RuntimeError(f"The API did not accept the {action} request.") from None

    def _interface_build_stale(self) -> bool:
        build_id = FRONTEND / ".next" / "BUILD_ID"
        server = FRONTEND / ".next" / "standalone" / "server.js"
        if not build_id.is_file() or not server.is_file():
            return True
        built = build_id.stat().st_mtime
        sources = [
            FRONTEND / name
            for name in ("package.json", "next.config.js", "tailwind.config.ts", "postcss.config.js", "tsconfig.json")
        ]
        sources.extend(path for path in (FRONTEND / "src").rglob("*") if path.is_file())
        return any(path.is_file() and path.stat().st_mtime > built for path in sources)

    def _build_interface(self) -> None:
        server = FRONTEND / ".next" / "standalone" / "server.js"
        if self._interface_build_stale():
            self.board.step("interface", "running", "Preparing interface (only after an update)")
            logger.info("Interface build is missing or out of date; building")
            next_bin = FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next"
            try:
                code, _ = self._run_tool(
                    [self.node, str(next_bin), "build"], log_name="interface-build",
                    timeout=900, cwd=FRONTEND,
                )
            except (OSError, TimeoutError):
                code = 1
            if code and not server.is_file():
                raise RuntimeError("The interface could not be built. See .local-logs\\interface-build.log.")
            if code:
                logger.warning("Interface build failed; starting the previous build")
        # The standalone server serves static assets only from its own folder.
        static = FRONTEND / ".next" / "static"
        if static.is_dir():
            shutil.copytree(static, server.parent / ".next" / "static", dirs_exist_ok=True)
        public = FRONTEND / "public"
        if public.is_dir():
            shutil.copytree(public, server.parent / "public", dirs_exist_ok=True)

    def _start_interface(self) -> None:
        self._build_interface()
        self._check_cancel()
        self.board.step("interface", "running", "Starting interface")
        env = self._service_env()
        env.update({
            "NODE_ENV": "production",
            "DASHBOARD_USERNAME": "",
            "DASHBOARD_PASSWORD": "",
            "HOSTNAME": "127.0.0.1",
            "PORT": "3000",
            "SURVEY_AGENT_STATUS_FILE": str(STATUS_FILE),
        })
        standalone = FRONTEND / ".next" / "standalone"
        self._spawn("interface", [self.node, str(standalone / "server.js")], env, cwd=standalone)
        # The interface starts while Docker and the database are also starting,
        # so a cold start after a reboot can easily take over a minute.
        self._wait_for(f"{DASHBOARD_URL}/api/desktop/status", "interface", timeout=300)
        self.board.step("interface", "done", "Running")

    def _preflight(self) -> None:
        if not self.python.is_file():
            raise RuntimeError("The project Python environment (.venv) is missing. Run the setup steps in README.md.")
        if not self.node or not (FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next").is_file():
            raise RuntimeError("Node.js or the interface dependencies are missing. Run 'npm install' in the frontend folder.")
        for key in ("API_KEY", "COOKIE_ENCRYPTION_KEY"):
            if not self.env.get(key):
                raise RuntimeError(f"{key} is not set in the project .env file.")

    def _clear_stale_services(self) -> None:
        """Remove services an earlier launcher left behind, so ports are free."""
        stale = stale_service_pids(list_processes(), ROOT, os.getpid())
        if stale:
            logger.warning("Stopping %s leftover service process(es) from an earlier session", len(stale))
            for pid in stale:
                kill_tree(pid)
            time.sleep(1)
        for url, port in ((f"{API_URL}/health", 8000), (f"{DASHBOARD_URL}/", 3000)):
            if reachable(url, 1):
                raise RuntimeError(
                    f"Another program is already using port {port}. Close it, then use Restart services."
                )

    def start(self, on_interface_ready=None) -> None:
        """Start the whole stack. Blocks until ready; raises on failure or cancel."""
        self._idle.clear()
        self.cancel.clear()
        interface_thread: threading.Thread | None = None
        try:
            self.board.reset()
            self._preflight()
            self._check_cancel()
            self._clear_stale_services()
            self._check_cancel()

            # The interface comes up first and in parallel, so its window can
            # show progress while the database and API are still starting.
            interface_error: list[BaseException] = []

            def interface():
                try:
                    self._start_interface()
                    if on_interface_ready is not None:
                        on_interface_ready()
                except BaseException as exc:  # Reported by the main start thread.
                    interface_error.append(exc)

            interface_thread = threading.Thread(target=interface, daemon=True, name="interface-start")
            interface_thread.start()

            self._configure_database()
            self._check_cancel()
            self._start_api()
            self._check_cancel()
            self._start_worker()
            interface_thread.join()
            if interface_error:
                raise interface_error[0]
            self._check_cancel()
            self.ready = True
            self.board.set_phase("ready", "All services are running")
            logger.info("Startup completed")
            self._supervisor = threading.Thread(target=self._supervise, daemon=True, name="supervise")
            self._supervisor.start()
        except StartupCancelled:
            logger.info("Startup cancelled")
            raise
        except Exception as exc:
            message = str(exc) if isinstance(exc, RuntimeError) else "Unexpected startup failure. See .local-logs\\tray.log."
            logger.exception("Startup failed")
            for step in self.board.snapshot()["steps"]:
                if step["state"] == "running":
                    self.board.step(step["key"], "error", message)
            self.board.set_phase("error", "Startup failed", message)
            raise RuntimeError(message) from None
        finally:
            if interface_thread is not None:
                # Never report "idle" while the interface thread could still spawn.
                interface_thread.join(timeout=30)
            self._idle.set()

    def _supervise(self) -> None:
        """Bring the API or the interface back if either exits while running."""
        restarts: dict[str, list[float]] = {"api": [], "interface": []}
        while not self.cancel.wait(5):
            for name, label, starter in (
                ("api", "API service", self._restart_api),
                ("interface", "Interface", self._start_interface),
            ):
                process = self.children.get(name)
                if process is None or process.poll() is None or self.cancel.is_set():
                    continue
                now = time.monotonic()
                recent = restarts[name] = [stamp for stamp in restarts[name] if now - stamp < 600]
                logger.error("%s exited with code %s", label, process.returncode)
                if len(recent) >= 5:
                    self.board.step(name, "error", "Stopped repeatedly")
                    self.board.set_phase("error", f"{label} keeps stopping", f"See .local-logs\\{name}.err.log, then use Restart services.")
                    return
                recent.append(now)
                self.board.step(name, "running", "Restarting")
                try:
                    starter()
                    self.board.set_phase("ready", "All services are running")
                except StartupCancelled:
                    return
                except Exception:
                    logger.exception("Automatic restart of %s failed", name)
                    self.board.step(name, "error", "Restart failed; retrying")

    def _restart_api(self) -> None:
        self._start_api()
        self._start_worker()

    # -- stop --------------------------------------------------------------

    def stop(self, *, stop_database: bool = True, close_window: bool = True) -> None:
        """Stop everything. Safe to call at any time, including during start()."""
        self.cancel.set()
        self.ready = False
        with self._tool_lock:
            tools = list(self._active_tools)
        for tool in tools:
            kill_tree(tool.pid)
        if not self._idle.wait(40):
            logger.warning("Startup did not stop within 40s; continuing shutdown")
        supervisor = self._supervisor
        if supervisor is not None and supervisor is not threading.current_thread():
            supervisor.join(timeout=20)  # It must not restart what is stopped below.
        self._supervisor = None

        api = self.children.get("api")
        if api is not None and api.poll() is None and self.env.get("API_KEY"):
            # Ends workers and their browsers and releases their run leases, so
            # an interrupted survey is resumed on the next start.
            try:
                self._api_action("kill-workers", timeout=8)
            except Exception:
                logger.info("Worker release request did not complete; terminating processes")
        for name, process in list(self.children.items()):
            if process.poll() is None:
                kill_tree(process.pid)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
            logger.info("Stopped %s", name)
        self.children.clear()
        for pid in stale_service_pids(list_processes(), ROOT, os.getpid()):
            kill_tree(pid)

        if stop_database and self.database_started:
            self.board.step("database", "running", "Stopping")
            try:
                self._supabase_cli("stop", timeout=DATABASE_STOP_SECONDS, cancellable=False)
            except Exception:
                logger.warning("Database stop did not complete; it will be reset on the next start")
            self.database_started = False
        if close_window and self.window is not None:
            if self.window.poll() is None:
                kill_tree(self.window.pid)
            self.window = None

    def open_app_window(self) -> None:
        """Show the interface as a standalone application window."""
        if focus_app_window():
            return
        browser = browser_executable()
        if browser is None:
            webbrowser.open(DASHBOARD_URL)
            return
        profile = window_profile_dir(browser)
        profile.mkdir(parents=True, exist_ok=True)
        self.window = subprocess.Popen([
            browser, f"--app={DASHBOARD_URL}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check", "--window-size=1440,920",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------
# Tray controller
# --------------------------------------------------------------------------


class Controller:
    """Runs every tray request on its own thread; menu callbacks only enqueue."""

    def __init__(self, runtime: LocalRuntime, board: StatusBoard, *, exit_process=os._exit):
        self.runtime = runtime
        self.board = board
        self.icon = None
        self.requests: queue.Queue[str] = queue.Queue()
        self.exit_process = exit_process
        self.quitting = False
        self._starter: threading.Thread | None = None
        self._last_phase = None
        board.on_change = self._on_status

    def request(self, action: str) -> None:
        self.requests.put(action)

    # Status → tooltip, icon colour and notifications.
    def _on_status(self, snapshot: dict) -> None:
        icon = self.icon
        if icon is None:
            return
        phase = snapshot["phase"]
        detail = snapshot.get("error") or snapshot.get("message") or ""
        try:
            icon.title = f"{WINDOW_TITLE} — {detail}"[:120]
            if phase != self._last_phase:
                icon.icon = make_icon(64, phase if phase in ("ready", "error", "stopping") else "starting")
                if phase == "ready":
                    icon.notify("All services are running. Click the tray icon to open the app.", WINDOW_TITLE)
                elif phase == "error":
                    icon.notify(snapshot.get("error") or "Startup failed.", f"{WINDOW_TITLE} — startup failed")
                self._last_phase = phase
        except Exception:
            logger.debug("Tray icon update failed", exc_info=True)

    def _begin_start(self) -> None:
        def run():
            try:
                self.runtime.start(on_interface_ready=self.runtime.open_app_window)
            except StartupCancelled:
                pass
            except Exception as exc:
                # The interface window shows the failed step when it is up;
                # otherwise this message is the only visible explanation.
                if "interface" not in self.runtime.children:
                    message_box(f"{exc}\n\nRight-click the PollPoint QA Agent tray icon and choose Restart services.")

        self._starter = threading.Thread(target=run, daemon=True, name="start")
        self._starter.start()

    def _quit(self) -> None:
        self.quitting = True
        logger.info("Quit requested")
        # Nothing below can keep the process alive longer than this.
        timer = threading.Timer(HARD_EXIT_SECONDS, lambda: self.exit_process(0))
        timer.daemon = True
        timer.start()
        try:
            if self.icon is not None:
                self.icon.visible = False  # Immediate, visible confirmation.
        except Exception:
            pass
        self.board.set_phase("stopping", "Shutting down")
        try:
            self.runtime.stop()
        except Exception:
            logger.exception("Shutdown step failed")
        self.board.set_phase("stopped", "PollPoint QA Agent is not running")
        logger.info("Shutdown completed")
        try:
            if self.icon is not None:
                self.icon.stop()
        except Exception:
            pass

    def run(self) -> None:
        self._begin_start()
        while True:
            action = self.requests.get()
            try:
                if action == "quit":
                    self._quit()
                    return
                if action == "open":
                    if "interface" in self.runtime.children:
                        self.runtime.open_app_window()
                elif action == "restart":
                    logger.info("Restart requested")
                    self.board.set_phase("stopping", "Restarting services")
                    # The window stays open and shows progress; a healthy
                    # database keeps running, a broken one is reset by start().
                    self.runtime.stop(stop_database=False, close_window=False)
                    self._begin_start()
                elif action == "logs":
                    os.startfile(LOGS)  # noqa: S606 - opens the local log folder
            except Exception:
                logger.exception("Tray action %s failed", action)


def _take_over_or_signal() -> int | None:
    """Second launch: show the running app, or take over from one that is exiting."""
    try:
        phase = json.loads(STATUS_FILE.read_text(encoding="utf-8")).get("phase")
    except (OSError, ValueError):
        phase = None
    if phase == "error":
        logger.info("Launcher already running after a failed start; asking it to retry")
        signal_event(RESTART_EVENT)
        return None
    if phase not in ("stopping", "stopped"):
        logger.info("Launcher already running; asking it to show the window")
        signal_event(OPEN_EVENT)
        return None
    # The previous launcher is shutting down; wait for it instead of failing.
    deadline = time.monotonic() + HARD_EXIT_SECONDS + 10
    while time.monotonic() < deadline:
        handle = acquire_single_instance()
        if handle is not None:
            return handle
        time.sleep(0.5)
    return None


def main() -> None:
    if "--create-icon" in sys.argv:
        write_icon()
        return
    if "--quit" in sys.argv:
        sys.exit(0 if signal_event(QUIT_EVENT) else 1)
    configure_logging()
    mutex = acquire_single_instance()
    if mutex is None:
        mutex = _take_over_or_signal()
        if mutex is None:
            return
    logger.info("Launcher started (pid %s)", os.getpid())
    join_kill_on_close_job()

    import pystray

    board = StatusBoard()
    runtime = LocalRuntime(board)
    controller = Controller(runtime, board)
    item = pystray.MenuItem
    icon = pystray.Icon(
        "PollPoint QA Agent",
        make_icon(64, "starting"),
        f"{WINDOW_TITLE} — starting",
        menu=pystray.Menu(
            item("Open PollPoint QA Agent", lambda _icon, _item: controller.request("open"), default=True),
            pystray.Menu.SEPARATOR,
            item("Restart services", lambda _icon, _item: controller.request("restart")),
            item("Open logs folder", lambda _icon, _item: controller.request("logs")),
            pystray.Menu.SEPARATOR,
            item("Quit PollPoint QA Agent", lambda _icon, _item: controller.request("quit")),
        ),
    )
    controller.icon = icon
    listen_for_event(QUIT_EVENT, lambda: controller.request("quit"))
    listen_for_event(OPEN_EVENT, lambda: controller.request("open"))
    listen_for_event(RESTART_EVENT, lambda: controller.request("restart"))

    def setup(tray_icon):
        tray_icon.visible = True
        threading.Thread(target=controller.run, daemon=True, name="controller").start()

    try:
        icon.run(setup=setup)
    finally:
        if not controller.quitting:
            # The message loop ended on its own (for example at sign-out).
            try:
                runtime.stop()
            except Exception:
                logger.exception("Shutdown after message loop exit failed")
        release_single_instance(mutex)
        logging.shutdown()
        # Leaving through os._exit closes the job handle, which ends any
        # process that is somehow still alive, and skips lingering threads.
        os._exit(0)


if __name__ == "__main__":
    main()
