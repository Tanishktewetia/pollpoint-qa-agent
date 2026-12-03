from pathlib import Path


def test_retry_migration_links_new_run_without_cascading_history_deletion():
    sql = Path("migrations/003_retry_run_checkpoint.sql").read_text(encoding="utf-8").lower()
    assert "add column if not exists retry_of_run_id uuid" in sql
    assert "references public.run_logs(id) on delete set null" in sql
    assert "create index if not exists run_logs_retry_of_run_id_idx" in sql
