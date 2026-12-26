# Insider Cronjob (monorepo)

Imported from `MarkZhuVUW/SEC4-Insider-cronjob` at `05c178ff8c225c366eccef12c5564ad5ffa63ac7`. Java/Maven source and tests are independent from the wealth calculator. Run `mvn -B -ntp package -DskipTests` and `java -cp target/classes:target/test-classes com.example.DiscordMessageFormatterTest` from this folder.

## Run and verify

The bot checks SEC Form 4 non-derivative purchases and sales against a USD threshold. Awards and option exercises are excluded. The default threshold is USD 500,000 and the default lookback is one day.

- For a safe test use [Insider / Discord Format CI](../../.github/workflows/insider-ci.yml). It exercises formatting, diagnostics, parsing and delivery failures with offline fixtures. It sends no production messages.
- For a real notification open **Actions → Insider / Daily Check → Run workflow** and select `master`. This [scheduled workflow](../../.github/workflows/insider-daily.yml) also runs at **11:30 UTC** daily. Manual dispatch has no custom inputs and uses the same configuration as the schedule. **It can send a real Discord message.** Check previous deliveries before running it again.
- A skipped job is not an empty report. Check that the canonical repository runs on `master` with both `PRODUCTION_MIGRATED` and `INSIDER_ENABLED` set to `true`. Keep only one schedule active across repositories.

## Configuration

The `insider-production` job reads existing Actions secrets and has only `contents: read` repository permission. It never updates settings. Keep values out of source control and logs.

| Secret | Purpose |
|---|---|
| `TICKERS` | Required comma-separated symbols. Case and surrounding spaces are ignored. Identical symbols are checked once, in first-seen order. |
| `DISCORD_WEBHOOK_URL` | Required delivery destination. |
| `THRESHOLD` | Minimum USD value passed to Java as `THRESHOLD_USD`. |
| `LOOKBACK` | Days to check, passed to Java as `LOOKBACK_DAYS`. |

An empty result distinguishes a search with no filings from a search with filings but no qualifying trades. A failed run can indicate incomplete coverage. See the recovery guidance below.

## Notification format

Each run displays a single Insider Alerts header showing the local Auckland run date, on the first message only. Each company has its own independently closed, color-coded `diff` block, with spacing between companies and compact dividers between trades. Multiple company blocks may share a Discord message. When a company fits in a fresh message, keep it together rather than splitting it across pages if prior companies occupy the current message. Oversized companies paginate at whole-trade boundaries, repeating the ticker heading with a continuation marker. Every message stays within Discord's 2,000-character content limit, including headers, whitespace and fences.


## Failure handling and diagnostics

The scheduled job reports a nonzero exit when data coverage is known to be incomplete or notification delivery fails. Exit 2 means notification delivery may have been partial; exit 3 means partial data coverage after a notification was delivered. Never automatically replay either job, because previously delivered Discord messages could be duplicated. An absent SEC daily index alone is not evidence of a failure on holidays or weekends; the browse fallback is recorded separately. The bot no longer prints raw failures or full notification bodies as fallback diagnostics.

An optional `INSIDER_DIAGNOSTIC_FILE` can be set by a **private** operator to an existing private directory's JSON file. The output is a bounded aggregate of fixed event identifiers and counts, with no ticker, message, URL, account, or exception details. The public GitHub Actions workflow does not upload these records or expose private diagnostics; its existing protected wrapper reveals only exit status. A private retention sink is needed to maintain 15 days of these records. Do not publish actual runtime files in this repository or its artifacts.
