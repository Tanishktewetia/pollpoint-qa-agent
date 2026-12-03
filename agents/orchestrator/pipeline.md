# LangGraph workflow

`load_account -> open_survey -> extract_question -> generate_answer -> fill_answer`

After a fill, extraction runs again to find conditional fields and reconcile
previously filled values. Once every visible field is answered, `check_next`
validates the form and either advances to another page, requests `submit_survey`,
or returns a terminal result.

Every node's route checks terminal status before continuing. Question/page
budgets, a graph recursion bound and a run timeout constrain execution.

The pipeline owns a BrowserSession and closes Chromium and Playwright in a
finally block. Live browser handles do not go into durable checkpoints.
Database checkpoints contain only audit/progress/intent and are fenced by the
worker's lease. Every form input, Next and Submit action is fenced before the
mutation because a site can submit in input/change handlers.

A submitted response is successful only when the confirmation condition is
observed. An interrupted/uncertain submission requires user review.
