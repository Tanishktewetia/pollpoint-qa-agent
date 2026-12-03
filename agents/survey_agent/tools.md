# Browser and model boundaries

BrowserSession (app/browser/adapter.py) owns async Playwright resources and
interactions. Native controls get stable DOM tags; filling and readback use
scoped locators. Dropdown options are selected by index and verified by label.

DOM quietness is observed after changes. Configure readiness_selector for panels
with asynchronous conditional work; it must become visible only when the panel
is ready. settle_ms controls the quiet interval, default 1500ms. No generic
browser can infer arbitrarily delayed JavaScript work without such a contract.

Gemini is created lazily in app/core/llm.py. LLM_MODEL, LLM_TIMEOUT_SECONDS and
LLM_MAX_ATTEMPTS control it. app/services/answering.py validates all answers and
handles facts and explicit attention instructions before model calls.

Saved cookies are encrypted by app/services/secrets.py. Browser traffic is
restricted away from private hosts by default, with a trusted local-panel opt-in.
Top-level navigation is limited to the configured dashboard and allowed_hosts.
