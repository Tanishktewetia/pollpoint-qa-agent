# Roadmap

What is built today and what comes next. The agent runs locally and in
Docker; it has not been deployed to a server yet.

## In place

- LangGraph pipeline with explicit nodes and a durable PostgreSQL job queue
  (atomic claims, leases, one active run per account, recovery after restarts).
- Headless Chromium runs with per-account encrypted cookies, password or
  emailed-code sign-in, and captcha detection that hands off to a person.
- Wake-up on schedule, on an invitation email (Gmail IMAP, Inbox and Spam), or
  on demand, with automatic retries for recoverable failures.
- Per-account knowledge base, persona profiles and answer styles.
- Points check before and after a survey when the account has a points selector.
- Dashboard with a live run inspector, run history, knowledge base and system health.
- About 600 Python tests against real Chromium, plus frontend and SQL smoke tests.
- GitHub Actions CI: ruff and pytest with headless Chromium, plus frontend tests,
  type checks and a production build on every push and pull request.

## Next

### QA report per run
- [ ] A findings list for each run, apart from the log: unlabeled fields,
      duplicate option labels, pages that would not advance, rejected answers,
      skip-logic dead ends and slow pages.
- [ ] Save the page HTML and a screenshot for each finding so it can be reproduced.
- [ ] Turn each fixed bug into a fixture in `tests/fixtures/pollpoint/`.

### Points ledger checks
- [ ] Read the survey's advertised reward from the dashboard card and compare
      it with the balance change; flag any mismatch or a double award.
- [ ] Read the balance from PollPoint's history page, where it is shown today.

### Alerts
- [ ] Email or Slack alert when a run ends in **Needs attention**, grouped by
      cause (sign-in, captcha, unsupported control, navigation, model,
      infrastructure), with the last log lines and a link to the run.
- [ ] Daily summary: runs, pass rate, findings and model cost.

### Coverage
- [ ] Matrix grids, ranking, custom sliders and star ratings.
- [ ] Many personas in parallel against one survey, to cover more branches.

### Delivery
- [ ] Build and publish the Docker images from CI on each release.
- [ ] Deploy the stack next to a PollPoint staging project and run it nightly.
