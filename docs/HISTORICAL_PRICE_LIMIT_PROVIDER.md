# Historical price-limit data provider

The paper-trading daily-bar evaluator requires an exact-date, sourced price-limit
snapshot. It never derives limits from OHLC or silently substitutes current
security status.

## Tushare provider

The optional Tushare `stk_limit` adapter fetches one requested trading date.
The official endpoint documents daily upper/lower limits from 2007-01-04,
a maximum 5,800 rows per request, and an account permission threshold of
2,000 points. Access is subject to the user's Tushare entitlement and rate
limits: https://tushare.pro/document/2?doc_id=183

Install the optional dependency and configure the token through the runtime
environment (never commit the token):

```bash
pip install -r requirements-market-data.txt
export TUSHARE_TOKEN='...'
```

After the matching unadjusted daily bars and stock master have been refreshed,
run:

```bash
python -m ashare.data.daily_price_limit_cli \
  --trade-date 2026-12-18 \
  --bar-source baostock
```

The importer stores only securities present in the local stock master. It
marks a security active only when the exact-source unadjusted bar reports
`tradestatus=1`, suspended when it reports `tradestatus=0`, and unknown
when the status is missing. Unknown status is rejected by the paper execution
evaluator. This adapter does not fetch or mutate production data by itself;
the CLI is an explicit operator action.

Tushare's response contains prices, not a complete security-status history.
Therefore status is cross-checked against the selected local daily-bar source.
An empty response, malformed code/date, duplicate security, missing price, or
unexpected response schema fails the import rather than inventing values.


## Scheduled refresh

The scheduler registers a separate weekday job at 17:15 China time by
default, after the normal 16:30 market refresh. It selects the latest date
present in verified (`quality_status=passed`) unadjusted bars from
`STOCK1_PRICE_LIMIT_BAR_SOURCE` (default `baostock`) and requests that exact
date from Tushare. The job is single-instance and coalesced.

Configure `TUSHARE_TOKEN` and, if needed, these optional settings:

- `STOCK1_PRICE_LIMIT_BAR_SOURCE` (default `baostock`)
- `STOCK1_PRICE_LIMIT_HOUR` (default `17`)
- `STOCK1_PRICE_LIMIT_MINUTE` (default `15`)

The scheduler remains globally disabled unless
`STOCK1_SCHEDULER_ENABLED=true` is explicitly set. No production scheduler
was enabled as part of this change. If no verified unadjusted bar exists, the
job skips without requesting data. Unknown security statuses are logged and
alerted, and remain ineligible for paper execution.
