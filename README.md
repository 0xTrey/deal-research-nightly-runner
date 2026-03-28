# deal-research-nightly-runner

Nightly pipeline that watches tomorrow's calendar for external meetings and auto-generates deal research Google Docs for net-new companies.

## What it does

1. Calls `watch_tomorrow_meetings.py` to scan tomorrow's Google Calendar
2. Identifies unique external companies (non-folloze.com attendees)
3. Skips any domain already in the seen-companies ledger
4. Runs `deal_research.py` for each queued company and parses the structured result payload
5. Records status, failed sections, degraded sections, and doc URL in the ledger
6. Alerts via email + Discord when a company run is blocked or degraded

## Schedule

Runs nightly at **21:30** via `<label-prefix>.deal-research-nightly-runner` LaunchAgent.
The LaunchAgent now calls `bootstrap.sh nightly` and does not source `~/.zshrc`.

## Setup

Register the Launch Agent (one-time):
```bash
launchctl load ~/Library/LaunchAgents/com.<your-user>.deal-research-nightly-runner.plist
```

Unregister:
```bash
launchctl unload ~/Library/LaunchAgents/com.<your-user>.deal-research-nightly-runner.plist
```

Check status:
```bash
launchctl list | grep deal-research-nightly
```

## Run manually

```bash
cd ~/Projects/deal-research-nightly-runner
./bootstrap.sh nightly
```

Run one company manually:

```bash
./bootstrap.sh company "Asana" "asana.com"
./bootstrap.sh company "Asana" "asana.com" --force
```

Run preflight only:

```bash
./bootstrap.sh doctor
```

## Seen-companies ledger

`~/.local/share/deal-research-nightly-runner/seen_companies.json`

Only `status=success` suppresses future automatic runs.
`blocked` and `error` entries remain rerunnable.

## Logs

Human logs and JSONL logs are written under:

`~/.local/share/deal-research-nightly-runner/runs/`

## Dependencies

- `~/Projects/watch-tomorrow-meetings/watch_tomorrow_meetings.py`
- `~/Projects/deal-research/deal_research.py`
- `bootstrap.sh` loads workflow-local `.env` plus these keychain secrets:
- `apollo-api`
- `tavily-api`
- `brave-search-api`
- `perplexity-api`
- `gemini-deal-research-api`
- `deepseek-api`
- `openai-api`
- `GOOGLE_DRIVE_FOLDER_ID` is loaded from the local `.env`, not shell startup files

## Path overrides (optional)

If your repos live outside `~/Projects`, set:

- `FOLLOZE_PROJECTS_ROOT`
- `WATCH_TOMORROW_MEETINGS_SCRIPT`
- `DEAL_RESEARCH_SCRIPT`
- `WATCH_TOMORROW_MEETINGS_JSON`
- `OPENCLAW_DEAL_INDEX_PATH`

## Development log

- 2026-02-25: Initial build. Wrote runner.py and Launch Agent plist. Patched deal_research.py with SKIP_BROWSER env check.
- 2026-03-28: Refit for explicit preflight, provider fallbacks, quality gating, alerts, and bootstrap isolation.
