"""pytest suite for the dateutil demo -- this is what pycell traces.

Run the bundle build with:

    python -m pycell build --entry app.py --trace-pytest "test_app.py -q" \\
        -o /tmp/dateutil_bundle.py
"""

import app


def test_days_between():
    assert app.days_between("2024-01-15", "2024-03-01") == 46
    assert app.days_between("March 1, 2024", "2024-01-15") == 46


def test_add_months_clamps_month_end():
    assert app.add_months("2024-01-31", 1) == "2024-02-29"


def test_main_entrypoint(capsys):
    d, m = app.main()
    assert d == 46
    assert m == "2024-02-29"
    assert "days between" in capsys.readouterr().out
