import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MARKET_TIMEZONE = ZoneInfo("America/New_York")
CLOSED_DATES = {
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 11, 26),
    date(2026, 12, 25),
}

EARLY_CLOSES = {
    date(2026, 11, 27): time(13, 0),
    date(2026, 12, 24): time(13, 0),
}

REGULAR_CLOSE = time(16, 0)

def build_sessions():
    sessions = []
    day = date(2026, 1, 1)

    while day <= date(2026, 12, 31):
        if day.weekday() < 5 and day not in CLOSED_DATES:
            closing_time = EARLY_CLOSES.get(day, REGULAR_CLOSE)
            close = datetime.combine(day, closing_time, tzinfo=MARKET_TIMEZONE)
            sessions.append([day.isoformat(), close.isoformat()])

        day += timedelta(days=1)

    return sessions

if __name__ == "__main__":
    print(json.dumps(build_sessions(), indent=2))