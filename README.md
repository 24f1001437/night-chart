# GA6 Night Chart — unattended watcher

Polls the GA6 "The chart without a CSV" question (`q-night-chart-server`) **every
30 seconds** from GitHub Actions, so it runs even when the laptop is off.

When a chart window opens it:

1. opens `/questionData` in headless Chromium (Playwright),
2. dumps chart-library data, SVG/DOM nodes, hover tooltips and JSON responses,
3. extracts the exact revenue per date code (Gemini vision as a last-resort fallback),
4. writes `report.json` (+ `extract.txt`), commits and pushes,
5. submits the commit permalink to the GA6 grader.

**Check everything with one command:**

```bash
bash check.sh
```

## Safety net at a glance

| Layer | Behaviour |
|---|---|
| Poll interval | 30 s, exactly as the question page does |
| Job length | ~5 h 50 m per run |
| Schedule | cron every 4 h → a run is always active or queued |
| Concurrency | one running + one pending; clean hand-off |
| Watchdog | every 30 min; re-dispatches if `status.json` is >35 min old |
| Page test | "View log" verified in headless Chromium |

## Live dashboard + log

**https://atul1226.in/ga6-night-chart/**
(alias: `https://22f2000145.github.io/ga6-night-chart/`, which redirects here)

Shows the current state (idle / chart open / done), last check in UTC and local time,
the score, and a **View log** button that loads every line of `logs.txt` — all
30-second checks. If the watcher ever goes quiet, the pill turns red and says so.

## LLM fallback (optional, free)

If the direct parsers (Chart.js / Plotly / ECharts / Highcharts / tooltips / JSON)
cannot find enough date codes, the watcher asks **Gemini** (free Google AI Studio
tier) to read the DOM dump + page screenshot. It is only called in that case.

- Secret `GEMINI_API_KEY` — key from https://aistudio.google.com/apikey (free, no card)
- Optional `GEMINI_MODEL` env (default `gemini-flash-latest`, falls back to `gemini-2.5-flash`)

Without the secret the watcher runs exactly as before (direct parsing only).

## Watchdog

`ga6-watchdog` runs every 30 min. If `status.json` is older than 35 min (or missing),
it dispatches `watch-ga6-chart` again, so a stalled schedule heals itself.
It goes idle once the score is 1 or the GA6 window has closed.

## Secrets

- `GA6_QUERY` — the query string from the **Open your chart** link, i.e.
  `email=...&quizSign=...&questionId=q-night-chart-server` (URL-encoded).
- `GEMINI_API_KEY` — optional free vision fallback.

Never commit either value. They live only in the repo's Actions secrets, and the
public logs redact the token and any email address.

## Manual run

Actions → **watch-ga6-chart** → **Run workflow** (or
`gh workflow run watch.yml --repo 22f2000145/ga6-night-chart`).
A 60-second smoke test: add `-f poll_seconds=60`.

## Documentation

- **[OPERATIONS.md](OPERATIONS.md)** — full manual: architecture, timeline, formats,
  troubleshooting, rotation, costs, cleanup, verified behaviour.
- **[check.sh](check.sh)** — one-command health report with a verdict.
- **[skills/ga6-night-chart](skills/ga6-night-chart/SKILL.md)** — portable agent skill
  (install: `cp -r skills/ga6-night-chart ~/.claude/skills/`).
- **[skills/README.md](skills/README.md)** — how to install the skill.
