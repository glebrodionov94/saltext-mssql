"""Round-trip independent local AG observations through the offline checker."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_readiness_mod as api
from saltext.mssql.utils import _ha

NOW = 1800000000000


@pytest.fixture
def lab(monkeypatch):
    timer = Mock()
    timer.time_ns.return_value = NOW * 1_000_000
    monkeypatch.setattr(api, "time", timer)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock())
    monkeypatch.setattr(_ha, "execute_query", Mock())


def catalog(node, role, **changes):
    caps = dict(
        major=16,
        engine=3,
        edition="Enterprise",
        server_name=node,
        instance_name="MSSQLSERVER",
        metadata=1,
        server_state=1,
        performance_state=1,
        hadr=1,
    )
    row = dict(
        group_name="SalesAG",
        database_name="Sales",
        replica_server_name=node,
        local_role=role,
        primary_replica="SQL01",
        database_id=5 + int(node[-1]),
        group_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        group_database_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        replica_id=f"cccccccc-cccc-cccc-cccc-ccccccccccc{node[-1]}",
        cluster_type=0,
        is_distributed=False,
        is_contained=False,
        is_suspended=False,
        connected_state_desc="CONNECTED",
        database_state_desc="ONLINE",
        synchronization_state_desc="SYNCHRONIZED",
        synchronization_health_desc="HEALTHY",
        unrelated="SECRET",
    )
    row.update(changes)
    return caps, row


def collect(node, role, **changes):
    caps, row = catalog(node, role, **changes)
    _ha.execute_query.side_effect = [{"rows": [caps], "columns": list(caps)}, {"rows": [row], "columns": list(row)}]
    return api.ag_database("SalesAG", "Sales", role, include_evidence=True)


def test_local_evidence_is_opt_in_and_allowlisted(lab):
    report = collect("SQL02", "SECONDARY")
    assert report["ready"] is True
    evidence = report["observation"]
    assert evidence["observed_at_ms"] == NOW
    assert evidence["server_name"] == "SQL02"
    assert evidence["primary_replica"] == "SQL01"
    assert "SECRET" not in json.dumps(report)
    sql = _ha.execute_query.call_args.args[1]
    assert "sys.dm_hadr_availability_group_states" in sql and "primary_replica" in sql
    assert "observation" not in collect("SQL01", "PRIMARY", is_suspended=True)
    assert api.ag_database("AG", "DB", "PRIMARY", include_evidence=1)["status"] == "invalid_input"
    assert api.connect.call_count == 2


@pytest.fixture
def reports(lab, monkeypatch):
    data = [collect("SQL02", "SECONDARY"), collect("SQL01", "PRIMARY")]
    monkeypatch.setattr(api, "connect", lambda *a: pytest.fail("offline check connected"))
    monkeypatch.setattr(_ha, "execute_query", lambda *a: pytest.fail("offline check ran SQL"))
    return json.loads(json.dumps(data))


def check(reports, **options):
    args = dict(group="SalesAG", database="Sales", primary="sql01", secondaries=["SQL02"])
    before = json.dumps(reports)
    answer = api.ag_peers(observations=reports, **{**args, **options})
    assert json.dumps(reports) == before
    return answer


def rejected(answer, status):
    assert answer == {"result": False, "ready": False, "status": status}


def test_converged_in_any_order(reports):
    assert check(reports) == {"result": True, "ready": True, "status": "ready"}
    assert check(reports[::-1])["ready"] is True


@pytest.mark.parametrize(
    "options",
    [
        {"secondaries": "SQL02"},
        {"secondaries": []},
        {"secondaries": ["SQL02", "sql02"]},
        {"secondaries": ["SQL01"]},
        {"primary": None},
        {"secondaries": [True]},
        {"group": ""},
        {"database": "Sales "},
        {"primary": "sql01\n"},
    ],
)
def test_invalid_expected_topology(reports, options):
    rejected(check(reports, **options), "invalid_input")


def test_exact_expected_set(reports):
    rejected(check(reports[:1]), "incomplete")
    rejected(check(reports + reports[:1]), "incomplete")
    rejected(check(reports, secondaries=["SQL02", "SQL03"]), "incomplete")
    rejected(check(reports, secondaries=["SQL03"]), "identity_mismatch")
    rejected(check([reports[0], reports[0]]), "duplicate")
    rejected(check([reports[1], reports[1]]), "duplicate")


@pytest.mark.parametrize("value", [True, 0, 601, -1, 1.5, None, "60"])
def test_age_policy(reports, value):
    rejected(check(reports, max_age=value), "invalid_input")


@pytest.mark.parametrize("index", [0, 1])
def test_freshness_includes_boundary_not_future(reports, index):
    row = reports[index]["observation"]
    row["observed_at_ms"] = NOW - 60_000
    assert check(reports)["ready"] is True
    rejected(check(reports, max_age=59), "stale")
    row["observed_at_ms"] -= 1
    rejected(check(reports), "stale")
    row["observed_at_ms"] = NOW + 1
    rejected(check(reports), "future")


@pytest.mark.parametrize("value", [None, "SECRET", True, float(NOW), -1])
def test_invalid_timestamp(reports, value):
    reports[0]["observation"]["observed_at_ms"] = value
    rejected(check(reports), "incomplete")


def test_incomplete_or_failed_reports(reports):
    for value in (None, {}, "SECRET", 1, []):
        rejected(check(value), "incomplete")
        rejected(check([reports[0], value]), "incomplete")
    for key in reports[0]:
        incomplete = reports[0].copy()
        del incomplete[key]
        rejected(check([incomplete, reports[1]]), "incomplete")
    for key in reports[0]["observation"]:
        partial = reports[0]["observation"].copy()
        del partial[key]
        rejected(check([dict(reports[0], observation=partial), reports[1]]), "incomplete")
    for key, value in (
        ("result", 1),
        ("ready", False),
        ("status", "timeout"),
        ("attempts", True),
        ("attempts", 0),
        ("observation", "SECRET"),
    ):
        rejected(check([dict(reports[0], **{key: value}), reports[1]]), "incomplete")


@pytest.mark.parametrize(
    "field, value, status",
    [
        ("group_id", "dddddddd-dddd-dddd-dddd-dddddddddddd", "identity_mismatch"),
        ("group_database_id", "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee", "identity_mismatch"),
        ("replica_id", "CCCCCCCC-CCCC-CCCC-CCCC-CCCCCCCCCCC1", "duplicate"),
        ("replica_id", "00000000-0000-0000-0000-000000000000", "identity_mismatch"),
        ("replica_id", 12345678901234567890123456789012, "incomplete"),
        ("database_id", False, "identity_mismatch"),
        ("group_name", "Other", "identity_mismatch"),
        ("database_name", "sales", "identity_mismatch"),
        ("replica_server_name", "SQL03", "identity_mismatch"),
        ("primary_replica", "SQL02", "primary_mismatch"),
        ("primary_replica", None, "incomplete"),
        ("cluster_type", 1, "unsupported"),
        ("is_distributed", True, "unsupported"),
        ("is_contained", True, "unsupported"),
        ("connected_state_desc", "DISCONNECTED", "disconnected"),
        ("is_suspended", True, "unavailable"),
        ("is_suspended", 0.0, "incomplete"),
        ("database_state_desc", "RESTORING", "unavailable"),
        ("synchronization_health_desc", "PARTIALLY_HEALTHY", "unavailable"),
        ("synchronization_state_desc", "SYNCHRONIZING", "synchronizing"),
        ("synchronization_state_desc", "NOT SYNCHRONIZING", "unavailable"),
    ],
)
def test_revalidate_evidence_not_summary(reports, field, value, status):
    reports[0]["observation"][field] = value
    rejected(check(reports), status)


@pytest.mark.parametrize(
    "roles",
    [
        ("PRIMARY", "PRIMARY"),
        ("SECONDARY", "SECONDARY"),
        ("PRIMARY", "SECONDARY"),
        ("RESOLVING", "PRIMARY"),
    ],
)
def test_split_or_swapped_role(reports, roles):
    for report, role in zip(reports, roles):
        report["observation"]["local_role"] = role
    rejected(check(reports), "wrong_role")


def test_all_secondaries_must_converge(reports):
    third = dict(
        reports[0],
        observation=dict(
            reports[0]["observation"],
            server_name="SQL03",
            replica_server_name="sql03",
            replica_id="cccccccc-cccc-cccc-cccc-ccccccccccc3",
            primary_replica="sql01",
            group_id=reports[0]["observation"]["group_id"].upper(),
        ),
    )
    reports.append(third)
    opts = dict(secondaries=["SQL03", "SQL02"])
    assert check(reports, **opts)["ready"] is True
    third["observation"]["synchronization_state_desc"] = "SYNCHRONIZING"
    rejected(check(reports, **opts), "synchronizing")


@pytest.mark.parametrize(
    "value",
    [
        "-cccccccc-cccc-cccc-cccc-ccccccccccc2",
        "ccccccccccccccccccccccccccccccc2",
        "cccccccc-cccc-cccc-cccc-cccccccccc_2",
        "{cccccccc-cccc-cccc-cccc-ccccccccccc2}",
    ],
)
def test_reject_non_catalog_guid_spelling(reports, value):
    reports[0]["observation"]["replica_id"] = value
    rejected(check(reports), "identity_mismatch")


def test_cli_json_inputs(reports):
    from salt.utils.args import parse_input

    args, kwargs = parse_input(
        [
            "group=SalesAG",
            "database=Sales",
            "primary=SQL01",
            'secondaries=["SQL02"]',
            "observations=" + json.dumps(reports, separators=(",", ":")),
            "max_age=60",
        ],
        condition=False,
    )
    assert api.ag_peers(*args, **kwargs)["ready"] is True


def test_timestamp_is_from_start_of_last_read(lab):
    caps, ready = catalog("SQL02", "SECONDARY")
    pending = dict(ready, synchronization_state_desc="SYNCHRONIZING")
    responses = iter([caps, pending, ready])
    api.time.monotonic.return_value = 0

    def read(conn, sql, params):
        if params:
            api.time.time_ns.return_value += 1_000_000_000
        row = next(responses)
        return {"rows": [row], "columns": list(row)}

    _ha.execute_query.side_effect = read
    report = api.ag_database("SalesAG", "Sales", "SECONDARY", timeout=30, include_evidence=True)
    assert report["attempts"] == 2
    assert report["observation"]["observed_at_ms"] == NOW + 1000


@pytest.mark.parametrize(
    "node, role, changes, status",
    [
        ("SQL02", "SECONDARY", {"primary_replica": None}, "incomplete"),
        ("SQL02", "SECONDARY", {"primary_replica": " "}, "incomplete"),
        ("SQL02", "SECONDARY", {"primary_replica": "sql02"}, "primary_mismatch"),
        ("SQL01", "PRIMARY", {"primary_replica": "SQL02"}, "primary_mismatch"),
        ("SQL01", "PRIMARY", {"group_id": "a" * 32}, "identity_mismatch"),
        ("SQL01", "PRIMARY", {"is_suspended": 0.0}, "incomplete"),
    ],
)
def test_no_successful_export_of_invalid_evidence(lab, node, role, changes, status):
    report = collect(node, role, **changes)
    assert report == {"result": False, "ready": False, "status": status, "attempts": 1}


def test_invalid_collection_time(lab):
    api.time.time_ns.return_value = 0
    report = collect("SQL01", "PRIMARY")
    assert report == {"result": False, "ready": False, "status": "incomplete", "attempts": 1}


def test_read_latency_counts_against_peer_freshness(lab):
    reports = [collect("SQL01", "PRIMARY"), collect("SQL02", "SECONDARY")]
    api.time.time_ns.return_value += 60_000_000_000
    assert check(reports)["ready"] is True
    api.time.time_ns.return_value += 1_000_000
    rejected(check(reports), "stale")
