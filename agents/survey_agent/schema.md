# Input and output

Pipeline input: `account_id`, optional `run_id`, optional async
`progress_callback(state)`. The account contains its URL, encrypted cookies
(decrypted internally), profile, answer policy, schedule, adapter and budgets.

Terminal output: `status`, `questions_answered`, `pages_visited`,
`run_log`, `error`, `review_reason`, `submission_attempted`,
`survey_complete`. No browser object, cookies or full account row is returned.

Statuses: success, no_survey, needs_review, failed. Queue lifecycle additionally
uses queued and in_progress. The worker persists run_log as run_logs.audit_log.
Each answer records question, type, answer, source and timestamp.

The Python contracts are in app/schemas/account.py, app/schemas/run.py and
app/core/state.py. Database contracts are in migrations/README.md.
