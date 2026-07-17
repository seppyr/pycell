"""Real-world demo: bundle an app that depends on python-dateutil (from PyPI).

python-dateutil is pure Python (plus its dependency `six`), so pycell can
embed and strip it. The app uses only parsing and relativedelta -- rrule,
easter, tz handling etc. should end up stubbed or package-complete-stubbed.
"""

from dateutil.parser import parse
from dateutil.relativedelta import relativedelta


def days_between(a, b):
    """Days between two date strings, any common format."""
    return abs((parse(b) - parse(a)).days)


def add_months(date_str, months):
    """Add calendar months (clamping to month end, like relativedelta does)."""
    return (parse(date_str) + relativedelta(months=months)).date().isoformat()


def main():
    d = days_between("2024-01-15", "March 1, 2024")
    m = add_months("2024-01-31", 1)
    print("days between 2024-01-15 and March 1, 2024:", d)
    print("2024-01-31 plus one month              :", m)
    return d, m


if __name__ == "__main__":
    main()
