# Example accounts

## PollPoint test participant

[`pollpoint-account.json`](pollpoint-account.json) is a starting payload for one
test participant on PollPoint. Replace the URL with your PollPoint preview or
staging deployment (a separate Supabase project, not production), then create
the participant in PollPoint and add it under **Accounts → Add account**.

The selectors come from PollPoint's own markup:

| Selector | PollPoint element |
| --- | --- |
| `assignment_selector` | The **Take survey** link on each dashboard card (`/surveys/<assignmentId>`) |
| `next_selector` | The survey runner's **Next** button |
| `submit_selector` | **Submit & earn** on the review step |
| `success_selector` | The completion page heading, "Thanks for making it count." |
| `login_selector` | The password field on the sign-in page |

`points_selector` is left empty because PollPoint shows the balance on its
history page, not the dashboard. Reading it from there is on the
[roadmap](../docs/ROADMAP.md).

The example is inactive and has no cookies or password. Enter those in the
dashboard, where they are encrypted, never in this file. Give each participant
a different persona under **Answer style** so runs cover different branches.

## Practice site

`python demo/panel.py` serves a small survey at
http://localhost:8080/panel.html. It asks for a name, an age, an occupation, an
opinion, and includes an attention check ("select Blue"). Set
`ALLOW_PRIVATE_NETWORK=true` for the worker and use:

```json
{
  "assignment_selector": "#assignment",
  "form_selector": "#panel",
  "success_selector": "#success",
  "allowed_hosts": []
}
```

The page resets on reload; it is a test fixture, not a full site.
