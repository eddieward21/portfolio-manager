"""Keep last known bond marks apart from the short-lived worker heartbeat."""

LIVE_KEY = "portfolio:fixed-income:live:v1"
SAVED_KEY = "portfolio:fixed-income:saved:v1"


def gateway_status(cache, now):
    from datetime import datetime
    from portfolio.paper_trading import session_open

    snapshot = cache.get(LIVE_KEY) or {}
    since = snapshot.get("offline_since")
    if since is not None:
        state = "attention" if now.timestamp() - since >= 300 else "reconnecting"
        return {"state": state, "since": since}
    if not snapshot or snapshot["status"] == "disconnected":
        return {"state": "unknown"}
    rows = snapshot["securities"]
    fresh = sum(1 for row in rows if row["status"] == "live" and row.get("quote_at")
                and 0 <= now.timestamp() - datetime.fromisoformat(row["quote_at"]).timestamp() <= 60)
    state = "live" if fresh else "stale" if session_open(now) else "closed"
    return {"state": state, "fresh": fresh, "total": len(rows)}


def cached(row):
    return {**row, "status": "cached" if row.get("quote_at") else "unavailable"}


def publish(cache, snapshot):
    saved = cache.get(SAVED_KEY) or {}
    previous = {row["cusip"]: row for row in saved.get("securities", [])}
    rows = []
    if saved and not any(row.get("quote_at") for row in snapshot["securities"]) and (
        set(previous) == {row["cusip"] for row in snapshot["securities"]}
    ):
        cache.set(LIVE_KEY, saved, timeout=30)
        return
    for row in snapshot["securities"]:
        old = previous.get(row["cusip"])
        bid, ask = row["bid"], row["ask"]
        # Restore a complete valuation together. Never pair prices from different snapshots.
        if old and (bid is None or ask is None or (bid > ask and not row.get("indicative"))) and (
            (bid is None and ask is None) or
            (old["bid"] is not None and old["ask"] is not None)
        ):
            row = cached(old)
        rows.append(row)
    snapshot["securities"] = rows
    if rows and any(row.get("quote_at") for row in rows):
        archive = {**snapshot, "status": "cached", "securities": [cached(row) for row in rows]}
        # Keep the original observation time while the underlying marks are unchanged.
        if any(archive[key] != saved.get(key) for key in ("securities", "curve", "historical")):
            cache.set(SAVED_KEY, archive, timeout=None)
    cache.set(LIVE_KEY, snapshot, timeout=30)


def read_snapshot(cache):
    current = cache.get(LIVE_KEY)
    if current is None or current["status"] == "disconnected":
        return cache.get(SAVED_KEY) or current
    if not any(row.get("bid") or row.get("ask") for row in current["securities"]):
        saved = cache.get(SAVED_KEY)
        if saved and {row["cusip"] for row in current["securities"]} == {
            row["cusip"] for row in saved["securities"]
        }:
            return saved
    return current
