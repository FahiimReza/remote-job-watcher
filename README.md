# Remote Job Watcher

A Discord-only job watcher that runs for free in GitHub Actions. Every 6 hours it checks [Remotive](https://remotive.com/api/remote-jobs), [Arbeitnow](https://www.arbeitnow.com/api/job-board-api), [RemoteOK](https://remoteok.com/api), [Jobicy](https://jobicy.com/api/v2/remote-jobs), and [Himalayas](https://himalayas.app/jobs/api) for new remote roles, keeps entry-level / junior technical and business-development matches, and posts them to a Discord webhook.

- Discord is the only notification channel; no email or other chat-platform integrations.
- At most **15 job alerts per run**, picked from level-signalled matches first, then category order, sent in Discord-safe batches of **10 embeds** per webhook message.
- Only non-matching jobs and successfully delivered matches are saved to `seen_jobs.json`; overflow matches are retried on a later run.
- Free to run: public repositories get unlimited GitHub Actions minutes; private repositories use the monthly free allowance.

## Repository layout

```text
.
├── .github/workflows/job_watcher.yml
├── .gitignore
├── job_watcher.py
├── tests/test_match.py
├── README.md
├── requirements.txt
└── seen_jobs.json
```

## Setup

### 1. Create a Discord webhook

1. Open your Discord server and go to the channel that should receive job alerts.
2. Click the channel's **Edit Channel** (gear) icon → **Integrations** → **Webhooks** → **New Webhook**.
3. Name it (for example, `Remote Job Watcher`), then click **Copy Webhook URL** and **Save**.

Keep the webhook URL private; anyone with it can post to that channel.

### 2. Add the webhook secret to GitHub

1. Push this repository to GitHub.
2. Open the repository and go to **Settings** → **Secrets and variables** → **Actions**.
3. Under **Repository secrets**, click **New repository secret**.
4. Set **Name** to `DISCORD_WEBHOOK_URL` and **Secret** to the webhook URL you copied.
5. Click **Add secret**.

### 3. Test locally with a dry run

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
python job_watcher.py --dry-run
```

`--dry-run` prints matching jobs to the terminal without posting to Discord, requiring `DISCORD_WEBHOOK_URL`, or changing `seen_jobs.json`.

To send a real digest locally (this updates `seen_jobs.json`):

```bash
# PowerShell
$env:DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/..."
python job_watcher.py

# macOS/Linux
DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..." python job_watcher.py
```

### 4. Trigger the first GitHub Actions run

1. Open the repository's **Actions** tab.
2. Select **Remote Job Watcher** in the left sidebar.
3. Click **Run workflow**, choose the `main` branch, and click **Run workflow** again to confirm.
4. Open the run and check the **Check for new remote jobs** step. The workflow runs unit tests first, then the watcher, and commits the updated `seen_jobs.json` back to the repository when its contents change.

The **Run workflow** form also has a **dry_run** checkbox: tick it to print matches in the Actions log without posting to Discord, changing `seen_jobs.json`, or committing anything.

After that, the workflow runs automatically at minute 55 of every 6th hour (`55 */6 * * *`, UTC). You can also start it manually at any time from the Actions tab.

## How matching works

A job is alerted when all of the following are true:

1. Its title does **not** contain `senior`, `sr`, `staff`, `principal`, `lead`, `manager`, `director`, or `architect`. (`lead` inside `lead generation` / `lead gen` is a BD skill, not a seniority title and is not excluded.)
2. Its location is **not** restricted to a blocked region (`us`, `usa`, `united states`, `uk`, `united kingdom`, `canada`, `eu`, `europe`, `european union`, `germany`, `emea`). Location strings are split into components, neutral words such as `remote` and `only` are stripped, worldwide / global strings always pass, and a role is blocked when every listed component is a blocked region (so `USA, Canada, USA timezones` is blocked, `Europe, Asia` is not).
3. Its title, tags, job types, or description match at least one non-generic skill from the ML/Data, Full-Stack, Automation, Audio/AI, Entry-Tech, or Business Development groups. The Business Development group must be anchored by a hit in the title, tags, or job types; description matches alone cannot add that tag.
4. It also has a level signal (`intern`, `internship`, `junior`, `entry level`, `entry-level`, `associate`, `representative`, `part-time`, `part time`, `freelance`, `contract`) **or** matches at least two specific skills.

Generic keywords (`ai`, `search`, `audio`, `bot`, `sql`) never count toward the skill threshold. Arbeitnow pages are followed up to 5 pages (1,500 newest jobs) and only jobs the API marks as remote are considered. Every job URL must start with `http://` or `https://`.

Before the 15-per-run cap is applied, matches are sorted: jobs with a level signal first, then by category order (ML/Data → Full-Stack → Automation → Audio/AI → Entry-Tech → Business Development), then title and company.

Note: Remotive's free API currently returns only its 10 most recent jobs (delayed 24h), so most coverage comes from the other four sources.

## Files

| File | Purpose |
| --- | --- |
| `job_watcher.py` | Fetches, filters, sorts, and delivers jobs; supports `--dry-run`. |
| `tests/test_match.py` | Unit tests for matching, location blocking, sorting, parsers, pagination, and seen state. |
| `requirements.txt` | Pins the only dependency, `requests==2.32.3`. |
| `seen_jobs.json` | Durable seen-job IDs (deduplicated, capped at 1500 newest), stored beside the script. |
| `.github/workflows/job_watcher.yml` | Runs tests and the watcher on a schedule and on demand (with a dry-run option), then commits state changes. |
| `.gitignore` | Ignores Python caches and virtual environments. |
| `README.md` | Setup and usage documentation. |

## Troubleshooting

- **`DISCORD_WEBHOOK_URL is not set`**: Add the repository secret, or use `--dry-run` for local testing.
- **No alerts on a scheduled run**: The logs show counts for fetched, unseen, matched, sent, and deferred jobs. If no jobs match, `seen_jobs.json` is unchanged.
- **Discord rate limit**: A `429` response is honored by sleeping for Discord's `retry_after` value and retrying once.
- **One job board is down**: The watcher logs a `[warn]` line, retries transient failures, and continues with the other sources. The job fails visibly only if a Discord delivery cannot be completed.
- **Unit tests fail**: Run `python -m unittest discover -s tests -v` locally; no network access is needed.
