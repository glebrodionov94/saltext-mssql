"""Offline regression checks for the pinned SqlServerDsc mapping."""

import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = runpy.run_path(str(ROOT / "tools/coverage/dsc.py"))
CHECK = LEDGER["check"]


@pytest.fixture
def rows():
    return LEDGER["mappings"](ROOT / "docs/coverage/ledger.tsv")


def _gap(rows):
    # Exercise the gap policy even when every pending feature has a related API.
    row = next(r for r in rows if r["name"] == "Test-SqlDscRSAccessible")
    row.update(status="gap", loaders="-", supported="-", test="-", live="-")
    return row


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


@pytest.fixture
def replace_source(monkeypatch):
    read = Path.read_text

    def replace(path, text):
        def modified(file, *args, **kwargs):
            if file == ROOT / path:
                return text
            return read(file, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", modified)

    return replace


@pytest.mark.parametrize("signature", [None, "(name, instance_name='wrong')"])
def test_loader_must_match_installed_contract(replace_source, signature):
    path = "tests/loader_checks/signatures.json"
    contract = json.loads((ROOT / path).read_text(encoding="utf-8"))
    name = "win_mssql_agent.alert_info"
    if signature is None:
        del contract["modules"][name]
    else:
        contract["modules"][name] = signature
    replace_source(path, json.dumps(contract))
    with pytest.raises(ValueError, match="signature.*e:win_mssql_agent.alert_info"):
        CHECK()


@pytest.mark.parametrize(
    "declaration,reason",
    [
        ('__load__ = ["absent"]', "unknown loader"),
        ('__func_alias__ = {"present": "renamed"}', "unknown loader"),
        ('def present(name): pass', "duplicate loader"),
    ],
)
def test_state_must_have_one_public_export(replace_source, declaration, reason):
    path = "src/saltext/mssql/states/win_mssql_agent_alert_mod.py"
    replace_source(path, (ROOT / path).read_text(encoding="utf-8") + "\n" + declaration)
    with pytest.raises(ValueError, match=reason + ".*s:win_mssql_agent_alert.present"):
        CHECK()


def test_duplicate_signature_key(replace_source):
    path = "tests/loader_checks/signatures.json"
    text = (ROOT / path).read_text(encoding="utf-8")
    name = '"win_mssql_agent.alert_info"'
    replace_source(path, text.replace(name, f'{name}: "()", {name}'))
    with pytest.raises(ValueError, match="duplicate signature.*win_mssql_agent.alert_info"):
        CHECK()


@pytest.mark.parametrize(
    "source,reason",
    [
        ("class Helper:\n    def test_one(self): pass", "broken test"),
        ("@pytest.fixture\ndef test_one(): pass", "broken test"),
        ("def test_one(): pass\ndef test_one(): pass", "ambiguous test"),
        ("def test_one(): pass\nclass TestOther:\n    def test_one(self): pass", "ambiguous test"),
    ],
)
def test_only_unique_test_definitions_count(rows, replace_source, source, reason):
    path = "tests/unit/test_dsc_ledger.py"
    replace_source(path, source)
    rows[0]["test"] = f"{path}::test_one"
    with pytest.raises(ValueError, match=reason + ".*test_one"):
        CHECK(rows)


def test_qualified_unittest_method(rows):
    path = "tests/unit/modules/test_win_mssql_agent.py"
    rows[0]["test"] = f"{path}::AgentTests::test_message_to_severity"
    CHECK(rows)
    rows[0]["test"] = f"{path}::WrongTests::test_message_to_severity"
    with pytest.raises(ValueError, match="broken test"):
        CHECK(rows)


@pytest.mark.parametrize(
    "follow_up,reason",
    [("-", "missing follow-up"), ("7", "scoped issue"), ("51 51", "duplicate follow-up")],
)
def test_gap_needs_a_scoped_issue(rows, follow_up, reason):
    row = _gap(rows)
    row["follow_up"] = follow_up
    with pytest.raises(ValueError, match=reason):
        CHECK(rows)


def test_duplicate_issue_in_index(replace_source):
    path = "docs/coverage/README.md"
    text = (ROOT / path).read_text(encoding="utf-8")
    issue = next(line for line in text.splitlines() if line.startswith("| 7 |"))
    replace_source(path, text + "\n" + issue + "\n")
    with pytest.raises(ValueError, match="duplicate issue.*7"):
        CHECK()


def test_gap_cannot_rely_on_a_pending_key(rows, replace_source):
    path = "docs/coverage/README.md"
    text = (ROOT / path).read_text(encoding="utf-8")
    replace_source(path, text + "\n| backlog | pending | Not filed |\n")
    row = _gap(rows)
    row["follow_up"] = "backlog"
    with pytest.raises(ValueError, match="scoped issue"):
        CHECK(rows)


@pytest.mark.parametrize(
    "column,value,reason",
    [
        ("supported", " - ", "missing or extra field"),
        ("doc", "docs/topics/../topics/agent.md", "broken evidence"),
        ("doc", (ROOT / "docs/topics/agent.md").as_posix(), "broken evidence"),
        ("doc", "docs/topics/AGENT.md", "broken evidence"),
    ],
)
def test_portable_evidence(rows, column, value, reason):
    rows[0][column] = value
    with pytest.raises(ValueError, match=reason):
        CHECK(rows)


def test_implemented_requires_test(rows):
    rows[0].update(status="implemented", test="-")
    with pytest.raises(ValueError, match="implementation needs a test"):
        CHECK(rows)


def test_checker_lists_partial_rows_without_witnesses(rows, capsys):
    runpy.run_path(str(ROOT / "tools/coverage/dsc.py"), run_name="__main__")
    output = capsys.readouterr().out.splitlines()
    expected = sorted(
        f"{r['kind']}:{r['name']}" for r in rows if r["status"] == "partial" and r["test"] == "-"
    )
    assert "partial without test: " + (" ".join(expected) or "none") in output


def test_partial_mapping_requires_executable_evidence(rows):
    row = next(item for item in rows if item["status"] == "partial")
    row["test"] = "-"
    with pytest.raises(ValueError, match="implementation needs a test"):
        CHECK(rows)
