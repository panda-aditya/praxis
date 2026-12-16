import importlib.util
from pathlib import Path

import pytest

from praxis.evaluation.stats import deflated_sharpe

_spec = importlib.util.spec_from_file_location(
    "refresh_deflated", Path(__file__).resolve().parent.parent / "jobs" / "refresh_deflated.py"
)
assert _spec
assert _spec.loader
job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(job)

PERF = {"daily_sharpe": 0.02, "days": 2000, "skew": -0.1, "kurt": 5.0}
MD = (
    "| configurations tried (trial registry) | 10 |\n"
    "| Sharpe the best of them would show by luck (daily) | 0.0249 |\n"
    "| deflated Sharpe | 0.305 |\n"
)


def test_more_configurations_tried_lowers_the_deflated_sharpe() -> None:
    few = job.refreshed(PERF, 10, 0.0002)
    many = job.refreshed(PERF, 23, 0.0002)
    assert many["trials"] == 23
    assert many["deflated_sharpe"] < few["deflated_sharpe"]
    assert many["deflated_sharpe"] == deflated_sharpe(0.02, 2000, 23, 0.0002, -0.1, 5.0)


def test_the_markdown_report_gets_the_new_figures_and_nothing_else() -> None:
    new = {"trials": 23, "expected_max_daily_sharpe": 0.0321, "deflated_sharpe": 0.1962}
    out = job.rewrite_md("# Report\n" + MD + "| Sharpe | 0.23 |\n", new)
    assert "| configurations tried (trial registry) | 23 |" in out
    assert "| Sharpe the best of them would show by luck (daily) | 0.0321 |" in out
    assert "| deflated Sharpe | 0.196 |" in out
    assert out.startswith("# Report\n")
    assert out.endswith("| Sharpe | 0.23 |\n")


def test_a_report_missing_a_line_is_an_error() -> None:
    with pytest.raises(SystemExit):
        job.rewrite_md(
            "| deflated Sharpe | 0.305 |\n",
            {"trials": 1, "expected_max_daily_sharpe": 0.0, "deflated_sharpe": 0.0},
        )
