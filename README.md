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
