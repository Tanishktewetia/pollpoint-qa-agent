# Survey workflow

The browser workflow loads one configured account, checks its panel for an
assignment, and fills it using saved facts and preferences.

The Gemini call is limited to opinion answering. Scheduling, option validation,
profile mapping, browser actions and run-state transitions are explicit code.
Attention instructions are matched to exact available options before model use.

Native controls are implemented; arbitrary custom widgets need site-specific
work. Site selectors and a readiness marker can be configured on the account.
Unknown facts, expired cookies and unsupported controls produce a review reason.

The agent is tested with local browser fixtures. Target-panel acceptance and
actual deployment are separate tasks.
