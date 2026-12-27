"""STOPAT metadata evidence is preview-only; use recording ODBC, never a live server."""

import json

import pytest

from tests.unit.modules.test_restore_chain import STOP
from tests.unit.modules.test_restore_chain import Server
from tests.unit.modules.test_restore_chain import at
from tests.unit.modules.test_restore_chain import call


def test_stop_at_report_explains_sql_2019_media(monkeypatch):
    server = Server()
    for row in server.headers:
        row["SoftwareVersionMajor"] = 15
        del row["TimeZone"], row["LastValidRestoreTime"]
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["result"] is False and result["phase"] == "metadata"
    assert "SQL Server 2022" in result["error"]
    evidence = result["stop_at_report"]
    assert evidence["ready"] is False and evidence["target_major"] == 16
    assert evidence["stop_at"] == STOP and evidence["clock"] is None
    assert evidence["sets"][-1] == {
        "step": 4, "source_major": 15, "has_time_zone": False,
        "backup_finish": at(40).isoformat(), "last_valid_restore_time": None,
        "has_bulk_logged_data": False,
    }
    assert result["step"] == 1 and not result["verified_media"] and not server.writes
    assert not any("AT TIME ZONE" in sql for sql in server.sql)
    json.dumps(result)


def test_ready_only_after_verify_and_clock_check(monkeypatch):
    server = Server()
    server.headers[2]["LastValidRestoreTime"] = at(29).replace(microsecond=123000)
    server.offsets = (180, 180)
    for row in server.headers:
        row.update(TimeZone="Russian Standard Time", BackupDescription="SENTINEL")
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["result"] and result["verified_media"] == [1, 2, 3, 4]
    evidence = result["stop_at_report"]
    assert evidence["ready"] is True and "step" not in result
    assert evidence["clock"] == {"zone": "Russian Standard Time", "before_minutes": 180,
                                 "after_minutes": 180}
    assert evidence["sets"][2]["last_valid_restore_time"] == "2026-03-01T10:29:00.123000"
    assert "SENTINEL" not in json.dumps(result) and not server.writes
    server.fail_after = "VERIFYONLY"
    failure = call(monkeypatch, server, stop_at_report=True)
    assert not failure["result"] and not failure["stop_at_report"]["ready"]
    assert failure["phase"] == "verify" and "SENTINEL" not in json.dumps(failure)
    assert not server.writes


def test_clock_change_evidence_does_not_authorize_stop(monkeypatch):
    server = Server()
    server.offsets = (-480, -420)
    for row in server.headers:
        row["TimeZone"] = "Pacific Standard Time"
    result = call(monkeypatch, server, stop_at_report=True)
    assert not result["result"] and not result["stop_at_report"]["ready"]
    assert result["stop_at_report"]["clock"] == {
        "zone": "Pacific Standard Time", "before_minutes": -480, "after_minutes": -420,
    }
    assert "clock change" in result["error"] and "step" not in result
    assert not result["verified_media"] and not server.writes


@pytest.mark.parametrize("step,field,value,reason", [
    (2, "TimeZone", None, "Missing or invalid TimeZone"),
    (3, "TimeZone", "Other", "TimeZone mismatch"),
    (3, "HasBulkLoggedData", True, "HasBulkLoggedData"),
    (4, "HasBulkLoggedData", None, "HasBulkLoggedData"),
    (4, "LastValidRestoreTime", "SENTINEL", "Missing or invalid LastValidRestoreTime"),
    (4, "LastValidRestoreTime", at(41), "after backup finish"),
    (4, "LastValidRestoreTime", at(28), "decreased"),
    (3, "LastValidRestoreTime", at(36), "after backup finish"),
    (4, "LastValidRestoreTime", at(35), "strictly later"),
    (4, "LastValidRestoreTime", at(34), "strictly later"),
])
def test_first_metadata_blocker(monkeypatch, step, field, value, reason):
    server = Server()
    server.headers[step - 1][field] = value
    result = call(monkeypatch, server, stop_at_report=True)
    assert reason in result["error"] and result["step"] == step
    assert not result["result"] and not result["stop_at_report"]["ready"]
    assert "SENTINEL" not in json.dumps(result)
    assert not result["verified_media"] and not server.writes


def test_first_crossing_must_be_final_log(monkeypatch):
    server = Server()
    server.headers[2].update(BackupFinishDate=at(37), LastValidRestoreTime=at(36))
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["step"] == 3 and "before the final log" in result["error"]
    assert not result["result"] and not server.writes


@pytest.mark.parametrize("options", [
    {"stop_at_report": "False"}, {"stop_at_report": 1}, {"stop_at_report": None},
    {"stop_at_report": True, "test": False, "confirm": True},
    {"stop_at_report": True, "stop_at": None},
])
def test_report_requires_explicit_preview_with_point(monkeypatch, options):
    server = Server()
    result = call(monkeypatch, server, **options)
    assert not result["result"] and "stop_at_report" in result["error"]
    assert result["phase"] == "input" and not server.sql


def test_default_preview_has_no_extra_evidence(monkeypatch):
    server = Server()
    result = call(monkeypatch, server)
    assert result["result"] and "stop_at_report" not in result and not server.writes


@pytest.mark.parametrize("report", [False, True])
def test_2019_target_cannot_prove_stop_even_with_new_headers(monkeypatch, report):
    server = Server()
    query = server.query

    def older_server(sql, args):
        rows = query(sql, args)
        if "SERVERPROPERTY" in sql:
            rows[0]["product_version"] = "15.0.2000.5"
        return rows

    server.query = older_server
    result = call(monkeypatch, server, stop_at_report=report, test=report, confirm=not report)
    assert not result["result"] and "SQL Server 2022 or newer target" in result["error"]
    if report:
        assert result["stop_at_report"] == {
            "target_major": 15, "stop_at": STOP, "sets": [], "clock": None, "ready": False,
        }
    assert not any("RESTORE" in sql for sql in server.sql)


@pytest.mark.parametrize("point", ["2026-02-30T12:00:00", STOP + "Z", "SENTINEL"])
def test_bad_stop_at_never_opens_connection(monkeypatch, point):
    server = Server()
    result = call(monkeypatch, server, stop_at_report=True, stop_at=point)
    assert not result["result"] and result["phase"] == "input" and "STOPAT" in result["error"]
    assert not server.closed and not server.sql and point not in json.dumps(result)


def test_missing_position_preserves_only_read_evidence(monkeypatch):
    server = Server()
    server.headers.pop(2)
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["step"] == 3 and not result["result"] and not server.writes
    assert [row["step"] for row in result["stop_at_report"]["sets"]] == [1, 2]
    assert result["stop_at_report"]["ready"] is False


def test_first_fork_error_does_not_blame_last_header(monkeypatch):
    server = Server()
    server.headers[0]["RecoveryForkID"] = None
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["step"] == 1 and not result["result"] and not server.writes


def test_report_identifies_layout_failure(monkeypatch):
    server = Server()
    server.files[0]["IsPresent"] = False
    result = call(monkeypatch, server, stop_at_report=True)
    assert not result["result"] and not server.writes
    assert result["step"] == 1 and not result["stop_at_report"]["ready"]
    assert result["stop_at_report"]["clock"]["zone"] == "UTC"


@pytest.mark.parametrize("offsets,reason", [
    (None, "not recognized"), ((False, 0), "incomplete"), ((-60, 0), "clock change"),
])
def test_distinguish_clock_blockers(monkeypatch, offsets, reason):
    server = Server()
    server.offsets = offsets
    result = call(monkeypatch, server, stop_at_report=True)
    assert not result["result"] and not result["stop_at_report"]["ready"]
    assert reason in result["error"] and "step" not in result and not server.writes


@pytest.mark.parametrize("report", [False, True])
def test_ambiguous_marker_cannot_be_overwritten_by_second_column(monkeypatch, report):
    server = Server()
    cursor = server.cursor

    def ambiguous_cursor():
        cur = cursor()
        execute = cur.execute

        def duplicate(sql, args=()):
            execute(sql, args)
            if sql.startswith("RESTORE HEADERONLY"):
                cur.description.insert(0, ("LastValidRestoreTime",))
                cur.rows = [(None,) + row for row in cur.rows]

        cur.execute = duplicate
        return cur

    server.cursor = ambiguous_cursor
    result = call(monkeypatch, server, stop_at_report=report, test=report, confirm=not report)
    assert not result["result"] and not server.writes and not result["verified_media"]
    assert "Ambiguous" in result["error"]


def test_prior_marker_equal_to_stop_requires_next_log(monkeypatch):
    server = Server()
    server.headers[2].update(BackupFinishDate=at(36), LastValidRestoreTime=at(35))
    result = call(monkeypatch, server, stop_at_report=True)
    assert result["result"] and result["stop_at_report"]["ready"] and not server.writes
    assert [s["stop_at"] for s in result["plan"] if s["type"] == "log"] == [STOP, STOP]
