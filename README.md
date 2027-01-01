# portfolio-manager

## Live equity charts

Run one worker alongside Django, using the same database and market-data cache.
Use the port configured in your IBKR Gateway and a separate client ID from the bond worker.

```sh
.venv313/bin/python manage.py stream_ibkr_equities --port 4001 --client-id 72
```

The command also reads `IBKR_GATEWAY_HOST`, `IBKR_GATEWAY_PORT` and `IBKR_EQUITIES_CLIENT_ID`.
Open a saved US stock on Equity and select 1D. During regular trading hours, the
worker requests read-only five-second trade bars and aggregates them into five-minute
candles. IBKR market data permissions are required. Demand expires 20 seconds after
the last poll. Stop the worker with Ctrl+C.

If there is no fresh IBKR bar, the chart uses the latest Yahoo Finance session.
The shared cache retains the last successful intraday history for up to seven days.
SMA windows count five-minute candles. VWAP uses typical price and available bar
volume, resetting each session. Volume and VWAP are estimates when a subscription
starts mid-candle or historical data has gaps.

The same worker supplies the six index tiles at the top of Equity, even when no
stock chart is open. Each tile displays the feed mode returned by IBKR. Hover
to see the quote timestamp or, when unavailable, its receipt time. The USD
Index uses the NYBOT DX cash index. Missing permissions can leave individual
tiles unavailable. Cached quotes retain their timestamps when the feed stops.

## Windows deployment

On the VM, sign in to IB Gateway and select **Settings → Configure → Lock and Exit → Auto Restart**.
Keep the Windows session signed in when disconnecting Remote Desktop. Gateway can restart daily
for up to a week between Sunday sign-ins. Reboots or security prompts can require earlier approval.
See the [IBKR Gateway guide](https://www.interactivebrokers.com/support/faq/content/ib-gateway-41571362).
The dashboard uses the bond worker as a Gateway indicator. Browser alerts require permission
and an open, visible dashboard. Check Gateway after five minutes of failed reconnects.

The existing PortfolioManagerDjango task must run
`.venv\Scripts\python.exe -m waitress --listen=127.0.0.1:8000 config.wsgi:application`
from either `C:\apps\portfolio-manager` or its `current` directory.
The runner needs file access and permission to read, stop and start the task.

For an original root task, the first deployment moves the old `.venv`, `config`
and `portfolio` folders into `before-versioned-deploy` and creates directory
junctions through `current`. Keep this backup. The database, cache and .env
stay at the root. The task definition is unchanged.

Push to main to deploy. To switch back, use Actions → Rollback Portfolio Manager
on main and enter a verified local release ID (for example `14-1`).
An incompatible database schema blocks rollback before the running app stops.

## Paper trading

Apply migrations and select **Paper trading** next to the profile icon. Each user
starts with $1,000,000 of virtual cash. Reset archives that account and its trades.
The simulator only reads IBKR market data. Keep Gateway's read-only API enabled.
Fills require a live two-sided USD stock or ETF quote during regular NYSE hours.
Buys use the ask, sells the bid, and valuations use the midpoint. The simulator
assumes immediate whole-share fills without fees, margin or market impact.

The project's runserver starts the paper worker automatically. For standalone
deployments, run one worker with the same database and shared market-data cache.

```sh
.venv313/bin/python manage.py stream_paper_portfolio --port 4001 --client-id 73
```

Use the configured Gateway port and a unique `IBKR_PAPER_QUOTES_CLIENT_ID`.
Keep the worker running to capture daily valuations. Overnight positions retain
their last marks until Yahoo Finance supplies the day's corporate action data
and a fresh IBKR price arrives. The simulator credits dividends on the ex-date.
The existing risk data sync supplies historical prices for eligible holdings.

## FX research

Open /fx/ while signed in. The read-only stream_ibkr_fx worker uses seven
IDEALPRO subscriptions and fetches one year of daily midpoint bars per pair.
It shares the Options Gateway host and port settings. IBKR_FX_CLIENT_ID
defaults to 76 and must be unique. Local runserver starts the worker unless
--no-workers is used. On Windows, run deploy/windows/install_history.ps1 once
as administrator from the active release to register PortfolioManagerFX.
Check Monitoring for quote coverage and history refreshes.

## Options research

Open /options/ while signed in. Use standard SMART stock and ETF chains with a
100-share multiplier. The page polls every five seconds. Requests expire after
20 seconds without renewal. Watchlists are per user and do not keep quotes active.
The charts show one long contract at mid before fees. Expected move uses ATM
call IV and calendar days. Check feed labels before interpreting cached values.

Run migrations before opening the page. Local runserver starts stream_ibkr_options
unless --no-workers is set. On Windows, run deploy/windows/install_history.ps1
once as administrator from the active release to add PortfolioManagerOptions.
The worker uses the shared IBKR_HOST and IBKR_PORT with a read-only session.
IBKR_OPTIONS_CLIENT_ID defaults to 75. IBKR_OPTIONS_LINES caps this worker at
48 simultaneous lines by default, including underlyings. Allow room for other
Gateway clients when setting it. Monitoring shows usage and fresh quote coverage.
