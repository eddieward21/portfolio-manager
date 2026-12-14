from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar


NEW_YORK = ZoneInfo("America/New_York")


def market_close(session):
    """Return the NYSE close for a trading date, including early closes."""
    calendar = get_calendar("XNYS")
    day = session.isoformat()
    if not calendar.is_session(day):
        return None
    return calendar.session_close(day).to_pydatetime()
