import sys

from app.workers import supervisor as sup


def test_supervisor_restarts_exited_worker(monkeypatch):
    monkeypatch.setattr(sup, "heartbeat_max_age", lambda: 1000)
    monkeypatch.setattr(sup, "CHECK_SECONDS", 0.01)
    sleeps = []
    s = sup.Supervisor(command=lambda: [sys.executable, "-c", "raise SystemExit(3)"])

    def sleep(seconds):
        sleeps.append(seconds)
        if seconds == 0.01:
            __import__("time").sleep(seconds)
        if s.restarts >= 3:
            s.stop()

    s.sleep = sleep
    s.run()
    assert s.restarts == 3
    # Backoff grows between quick crashes instead of spinning.
    backoffs = [x for x in sleeps if x != 0.01]
    assert backoffs == [5, 10, 20]


def test_supervisor_replaces_hung_worker(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(sup, "heartbeat_max_age", lambda: 60)
    monkeypatch.setattr(sup.health, "heartbeat_age", lambda: 500.0)
    s = sup.Supervisor(
        command=lambda: [sys.executable, "-c", "import time; time.sleep(60)"],
        clock=lambda: now[0],
    )
    stopped = []
    real_stop = sup.stop_tree
    monkeypatch.setattr(sup, "stop_tree", lambda p: (stopped.append(p.pid), real_stop(p)))

    def sleep(seconds):
        now[0] += 30
        if stopped:
            s.stop()

    s.sleep = sleep
    s.run()
    assert stopped and s.restarts == 1


def test_kill_orders_supervisor_first():
    from app.api.routes.system import count_workers, select_targets

    processes = [
        (5, 1, "python -m app.workers.scheduler"),
        (9, 1, "python -m app.workers.supervisor"),
        (4, 9, "python -m app.workers.scheduler"),
    ]
    workers, _ = select_targets(processes, own_pid=0)
    assert workers[0] == 9
    assert count_workers(processes, own_pid=0) == 2


def test_reused_parent_pid_is_not_treated_as_child():
    from app.api.routes.system import select_targets

    processes = [
        (50, 1, "unrelated.exe", 100),  # started by an earlier process that also had PID 60
        (60, 1, "python -m app.workers.supervisor", 500),
        (61, 60, "python -m app.workers.scheduler", 510),
        (62, 61, "chrome.exe", 520),
        (63, 60, "old-tool.exe", 90),  # older than PID 60's current owner
    ]
    workers, descendants = select_targets(processes, own_pid=0)
    assert workers == [60, 61]
    assert descendants == [62]


def test_desired_state_round_trip(monkeypatch, tmp_path):
    from app.api.routes import system

    monkeypatch.setattr(system, "desired_state_path", lambda: tmp_path / "desired")
    assert system.desired_running()  # default: keep a worker running
    system.set_desired("stopped")
    assert not system.desired_running()
    system.set_desired("running")
    assert system.desired_running()
