"""Offline regression checks for the pinned SqlServerDsc mapping."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = runpy.run_path(str(ROOT / "tools/coverage/dsc.py"))
CHECK = LEDGER["check"]


@pytest.fixture
def rows():
    return LEDGER["mappings"](ROOT / "docs/coverage/ledger.tsv")


def test_pinned_inventory():
    assert CHECK() == {"class": 7, "mof": 32, "function": 170, "common": 24, "manifest": 3}


def test_missing_mapping(rows):
    with pytest.raises(ValueError, match="missing mappings"):
        CHECK(rows[1:])


def test_duplicate_even_if_total_is_unchanged(rows):
    rows[1] = rows[0]
    with pytest.raises(ValueError, match="duplicate mapping"):
        CHECK(rows)


@pytest.mark.parametrize(
    "column,value,reason",
    [
        ("name", "SqlImaginary", "unknown mapping"),
        ("loaders", "s:win_mssql_agent_alert.imaginary", "unknown loader"),
        ("loaders", "e:win_mssql.ping e:win_mssql.ping", "duplicate loader"),
        ("test", "tests/unit/modules/test_win_mssql.py::test_missing", "broken test"),
        ("doc", "docs/topics/missing.md", "broken evidence"),
        ("doc", "docs/../README.md", "broken evidence"),
        ("follow_up", "-", "missing follow-up"),
        ("follow_up", "unknown", "unknown follow-up"),
        ("status", "done", "unknown status"),
        ("status", "live-verified", "broken evidence"),
        ("difference", "-", "limits"),
        ("gate", "", "missing or extra field"),
    ],
)
def test_bad_mapping(rows, column, value, reason):
    row = next(r for r in rows if r["name"] == "SqlAgentAlert")
    row[column] = value
    with pytest.raises(ValueError, match=reason):
        CHECK(rows)


def test_edited_inventory_cannot_hide_a_missing_mapping(tmp_path):
    path = tmp_path / "upstream.tsv"
    path.write_text("kind\tname\n", encoding="utf-8")
    with pytest.raises(ValueError, match="inventory drift"):
        CHECK([], upstream=path)


def test_misdirected_issue_link(tmp_path):
    text = (ROOT / "docs/coverage/README.md").read_text(encoding="utf-8")
    path = tmp_path / "README.md"
    path.write_text(text.replace("/issues/7)", "/issues/77)"), encoding="utf-8")
    with pytest.raises(ValueError, match="broken issue URL"):
        CHECK(guide=path)


def test_no_self_certification(rows):
    row = next(r for r in rows if r["name"] == "SqlAudit")
    row.update(status="live-verified", live="docs/coverage/README.md")
    with pytest.raises(ValueError, match="live report"):
        CHECK(rows)
