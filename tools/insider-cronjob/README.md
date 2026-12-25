# Insider Cronjob (monorepo)

Imported from `MarkZhuVUW/SEC4-Insider-cronjob` at `05c178ff8c225c366eccef12c5564ad5ffa63ac7`. Java/Maven source and tests are independent from the wealth calculator. Run `mvn -B -ntp package -DskipTests` and `java -cp target/classes:target/test-classes com.example.DiscordMessageFormatterTest` from this folder.

## Production cutover

The new [scheduled workflow](../../.github/workflows/insider-daily.yml) is gated by repository variable `INSIDER_ENABLED=true`. Keep the old repository's schedule active until this configuration is ready. In the monorepo Actions settings, configure `TICKERS`, `THRESHOLD`, `LOOKBACK` with the old values, secret `DISCORD_WEBHOOK_URL`, and optionally `PAT` with Variables read/write permissions for this repository. Disable the old scheduled workflow before enabling the new one; run a manual check and verify Discord. Never put secrets into source files. The daily cron runs once at 11:30 UTC, 2–3 hours before the regular US market open (Auckland local time shifts with daylight saving). The manual input is named `update_vars`, not `update_secrets`.

The [independent CI](../../.github/workflows/insider-ci.yml) runs only on Insider code/workflow changes. GitHub Pages does not publish this directory.

# SEC4-Insider-cronjob

A Java bot that runs on GitHub Actions to check for large insider transactions (>500k USD by default) for specified US stock tickers, and posts grouped alerts to Discord.

## Features

<img width="1206" height="2622" alt="124c8c6a6c8b33514828527908d2c2d4" src="https://github.com/user-attachments/assets/07e4b9ec-45d8-4c35-ae86-306cd23f52ad" />

- Checks SEC Form 4 filings within a configurable lookback window
- Filters non-derivative purchase (P) and sale (S) transactions over a configurable threshold
- Excludes awards (A) and option exercises (M) to avoid RSU-related noise
- Sends grouped, color-coded notifications via Discord webhook
- Runs **once daily** at 11:30 UTC (06:30 EST / 07:30 EDT), or manually via workflow dispatch
- edit and save `TICKERS` / `THRESHOLD` / `LOOKBACK` directly from the "Run workflow" button

## Setup

1. Fork this repository.
2. Create a Discord webhook:
   - In Discord: `Server Settings` → `Integrations` → `Webhooks` → `New Webhook`.
   - Pick the channel for alerts and copy the webhook URL.
3. Add repository secrets under `Settings` → `Secrets and variables` → `Actions`:
   - `DISCORD_WEBHOOK_URL` — your Discord webhook URL.
   - `PAT` — a **Personal Access Token** with `repo` scope (Fine-grained: `Secrets: read & write` on this repository). Required only if you want to update the three secrets above from the workflow UI.

## Usage

### Scheduled runs

Runs automatically at **11:30 UTC** every day (23:30 NZST / 00:30 NZDT the next day), using the values in `TICKERS`, `THRESHOLD`, and `LOOKBACK` variables.

### Manual run

Go to the `Actions` tab → `Daily Insider Check` → `Run workflow`. You'll see four inputs:

| Input | Purpose |
|---|---|
| `update_secrets` (checkbox) | If **checked**, the workflow first overwrites the `TICKERS` / `THRESHOLD` / `LOOKBACK` secrets with whatever you typed below (blank fields keep their existing secret value), then runs the check using the new values. If **unchecked**, secrets are not modified — any value you type is used **only for this one run**. |
| `tickers` | Tickers to check (comma-separated). |
| `threshold` | USD threshold for this run or for the new secret value. |
| `lookback` | Lookback days for this run or for the new secret value. |

Secret update only proceeds if `PAT` is set. The main check job runs only after the secret-update step succeeds (or is skipped), so a partial update never leaves you in a broken state.

### Ticker format

`BRKB` or `BRK-B` are supported; `BRK.B` is not. Input is case-insensitive.

## Notification format

Each run displays a single Insider Alerts header showing the local Auckland run date, on the first message only. Each company has its own independently closed, color-coded `diff` block, with spacing between companies and compact dividers between trades. Multiple company blocks may share a Discord message. When a company fits in a fresh message, keep it together rather than splitting it across pages if prior companies occupy the current message. Oversized companies paginate at whole-trade boundaries, repeating the ticker heading with a continuation marker. Every message stays within Discord's 2,000-character content limit, including headers, whitespace and fences.


## Failure handling and diagnostics

The scheduled job reports a nonzero exit when data coverage is known to be incomplete or notification delivery fails. Exit 2 means notification delivery may have been partial; exit 3 means partial data coverage after a notification was delivered. Never automatically replay either job, because previously delivered Discord messages could be duplicated. An absent SEC daily index alone is not evidence of a failure on holidays or weekends; the browse fallback is recorded separately. The bot no longer prints raw failures or full notification bodies as fallback diagnostics.

An optional `INSIDER_DIAGNOSTIC_FILE` can be set by a **private** operator to an existing private directory's JSON file. The output is a bounded aggregate of fixed event identifiers and counts, with no ticker, message, URL, account, or exception details. The public GitHub Actions workflow does not upload these records or expose private diagnostics; its existing protected wrapper reveals only exit status. A private retention sink is needed to maintain 15 days of these records. Do not publish actual runtime files in this repository or its artifacts.
