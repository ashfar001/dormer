"""Reading dates people typed into a filter or an address bar."""
import datetime


def parse_day(value, default=''):
    """*value* as an ISO day (``2026-03-31``), or *default* when it isn't a real date.

    Filters keep the string so the page can show it back in its date box.
    """
    try:
        return datetime.date.fromisoformat((value or '').strip()).isoformat()
    except ValueError:
        return default
