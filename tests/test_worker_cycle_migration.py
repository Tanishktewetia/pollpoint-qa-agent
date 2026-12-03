from pathlib import Path


def test_worker_cycle_migrations_keep_atomic_realtime_and_schedule_fidelity():
    realtime = Path("migrations/007_event_driven_worker.sql").read_text(encoding="utf-8").lower()
    fidelity = Path("migrations/008_worker_cycle_schedule_fidelity.sql").read_text(encoding="utf-8").lower()
    assert "create or replace function public.survey_worker_cycle" in realtime
    assert "create or replace function public.survey_worker_cycle" in fidelity
    assert "survey_recover_expired_leases" not in fidelity  # recovery is inline in the RPC
    assert "survey_enqueue_due_runs" not in fidelity  # due scheduling is inline in the RPC
    assert "scheduled check started" in fidelity
    assert "for update of a skip locked" in realtime
    assert "for update skip locked" in fidelity
    assert "supabase_realtime" in realtime
    assert "public.run_logs" in realtime and "public.survey_accounts" in realtime
