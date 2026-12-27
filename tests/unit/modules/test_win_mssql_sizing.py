"""Read-only sizing policy and SQL boundary."""

import copy
import inspect
import re
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _sizing


def sample():
    host = {
        "major_version": 15,
        "edition": "Standard Edition (64-bit)",
        "is_clustered": 0,
        "physical_memory_mb": 8191,
    }
    nodes = [{"node_id": 0, "schedulers": 12}]
    options = [
        ("max degree of parallelism", 1, 1, 0, 32767),
        ("min server memory (MB)", 0, 16, 0, 2147483647),
        ("max server memory (MB)", 7372, 7372, 128, 2147483647),
    ]
    keys = ("name", "value", "value_in_use", "minimum", "maximum")
    return host, nodes, [dict(zip(keys, row)) for row in options]


def test_dynamic_plan_is_stable_and_preserves_configured_minimum():
    data = sample()
    original = copy.deepcopy(data)
    plan = _sizing.plan(*data)
    assert plan["recommended"] == {"maxdop": 8, "min_memory_mb": 0, "max_memory_mb": 6143}
    assert plan["evidence"]["physical_memory_mb"] == 8191
    assert plan["evidence"]["nodes"] == data[1]
    assert plan["current"]["min_memory_mb"]["value_in_use"] == 16
    assert plan["changes"] == {
        "maxdop": {"old": 1, "new": 8},
        "max_memory_mb": {"old": 7372, "new": 6143},
    }
    assert _sizing.plan(*data) == plan
    assert data == original


@pytest.mark.parametrize(
    "counts,expected", [([1], 1), ([5, 12], 5), ([12, 12], 12), ([19, 20], 9), ([40, 40], 16)]
)
def test_dynamic_maxdop_uses_smallest_online_node(counts, expected):
    host, _, options = sample()
    nodes = [{"node_id": i, "schedulers": count} for i, count in enumerate(counts)]
    plan = _sizing.plan(host, list(reversed(nodes)), options)
    assert plan["recommended"]["maxdop"] == expected
    assert plan["evidence"]["nodes"] == nodes


def test_percentages_round_down_and_explain_the_basis():
    policy = _sizing.Policy(maxdop=0, min_memory_percent=10, max_memory_percent=80)
    plan = _sizing.plan(*sample(), policy)
    assert plan["recommended"] == {"maxdop": 0, "min_memory_mb": 819, "max_memory_mb": 6552}
    assert plan["inputs"]["min_memory_percent"] == 10
    assert plan["inputs"]["max_memory_percent"] == 80


def test_explicit_values_can_match_even_with_normalized_running_minimum():
    policy = _sizing.Policy(maxdop=1, min_memory_mb=0, max_memory_mb=7372)
    assert _sizing.plan(*sample(), policy)["changes"] == {}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"maxdop": True}, {"maxdop": -1}, {"maxdop": "4"}, {"maxdop": 1.5},
        {"min_memory_mb": -1}, {"max_memory_mb": False}, {"min_memory_percent": True},
        {"min_memory_percent": -1}, {"max_memory_percent": 0}, {"max_memory_percent": 100},
        {"max_memory_percent": "75"}, {"min_memory_percent": 12.5},
        {"min_memory_mb": 0, "min_memory_percent": 0},
        {"max_memory_mb": 4096, "max_memory_percent": 75},
    ],
)
def test_reject_ambiguous_or_untyped_policy(kwargs):
    with pytest.raises(_sizing.Refusal):
        _sizing.Policy(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"maxdop": 13}, {"min_memory_mb": 6600}, {"max_memory_mb": 127},
        {"min_memory_percent": 50, "max_memory_mb": 4000}, {"max_memory_mb": 8191},
    ],
)
def test_reject_impossible_targets(kwargs):
    with pytest.raises(_sizing.Refusal):
        _sizing.plan(*sample(), _sizing.Policy(**kwargs))


@pytest.mark.parametrize(
    "field,value",
    [
        ("major_version", "15"), ("major_version", 13), ("major_version", 18),
        ("edition", None), ("edition", "Express Edition"), ("edition", "Unknown"),
        ("is_clustered", 1), ("is_clustered", False),
        ("physical_memory_mb", 0), ("physical_memory_mb", 8191.5),
    ],
)
def test_unsupported_or_missing_host_evidence(field, value):
    host, nodes, options = sample()
    host[field] = value
    with pytest.raises(_sizing.Refusal):
        _sizing.plan(host, nodes, options)


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda n, o: n.clear(),
        lambda n, o: n.append(n[0]),
        lambda n, o: n[0].update(schedulers=0),
        lambda n, o: n[0].update(node_id=False),
        lambda n, o: o.pop(),
        lambda n, o: o.append(o[0]),
        lambda n, o: o[1].update(value=True),
        lambda n, o: o[1].update(value_in_use="16"),
        lambda n, o: o[0].update(maximum=4),
        lambda n, o: o[2].update(minimum=None),
    ],
)
def test_missing_duplicate_or_untyped_catalog_data(corrupt):
    host, nodes, options = sample()
    corrupt(nodes, options)
    with pytest.raises(_sizing.Refusal):
        _sizing.plan(host, nodes, options)


def test_conservative_standard_edition_ceiling_is_not_a_silent_override():
    host, nodes, options = sample()
    host["physical_memory_mb"] = 512 * 1024
    plan = _sizing.plan(host, nodes, options)
    assert plan["recommended"]["max_memory_mb"] == 128 * 1024
    with pytest.raises(_sizing.Refusal):
        _sizing.plan(host, nodes, options, _sizing.Policy(max_memory_percent=75))
    host["edition"] = "Enterprise Edition: Core-based Licensing (64-bit)"
    assert _sizing.plan(host, nodes, options)["recommended"]["max_memory_mb"] == 384 * 1024


def test_only_projected_fields_escape_into_the_plan():
    host, nodes, options = sample()
    for row in (host, *nodes, *options):
        row["unrelated"] = "sentinel"
    assert "sentinel" not in repr(_sizing.plan(host, nodes, options))


@pytest.fixture
def api(monkeypatch):
    from saltext.mssql.modules import win_mssql_sizing_mod as module

    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(module, "connect", Mock())
    monkeypatch.setattr(module, "_local_machine", lambda: "LAB")
    return module


def reads(instance="MSSQLSERVER", machine="lab"):
    host, nodes, options = sample()
    host.update(instance_name=instance, machine=machine)
    return [{"rows": [host]}, {"rows": nodes}, {"rows": options}]


def test_local_read_only_plan_repeats_identically(api, monkeypatch):
    read = Mock(side_effect=reads("ERP") + reads("ERP"))
    monkeypatch.setattr(api, "execute_query", read)
    args = {"instance_name": "erp", "maxdop": 2, "min_memory_percent": 20, "max_memory_mb": 7000}
    result = api.plan(**args)
    assert result["result"] is True and result["instance_name"] == "ERP"
    assert result["recommended"] == {"maxdop": 2, "min_memory_mb": 1638, "max_memory_mb": 7000}
    assert api.plan(**args) == result
    assert api.connect.call_count == api.connect.return_value.close.call_count == 2
    api.connect.assert_called_with("erp", {}, 5, "master")
    assert read.call_count == 6
    for call in read.call_args_list:
        conn, sql = call.args
        assert conn is api.connect.return_value
        assert sql.strip().upper().startswith("SELECT ")
        assert not re.search(r";|\b(EXEC|RECONFIGURE|UPDATE|INSERT|DELETE|ALTER|INTO)\b", sql, re.I)
    # No hidden cursor, commit or alternate write route.
    assert [call[0] for call in api.connect.return_value.method_calls] == ["close", "close"]


def test_loader_and_preview_only_signature(api, monkeypatch):
    monkeypatch.setattr(api, "is_windows", lambda: False)
    assert api.__virtual__()[0] is False
    monkeypatch.setattr(api, "is_windows", lambda: True)
    assert api.__virtual__() == "win_mssql_sizing"
    assert "win_mssql_sizing.plan instance_name=" in api.plan.__doc__
    assert set(inspect.signature(api.plan).parameters) == {
        "instance_name", "maxdop", "min_memory_mb", "max_memory_mb",
        "min_memory_percent", "max_memory_percent",
    }
    with pytest.raises(TypeError):
        api.plan(test=False, confirm=True)
    api.connect.assert_not_called()


def test_invalid_policy_is_rejected_before_connection(api):
    result = api.plan(max_memory_percent="sentinel")
    assert result["result"] is False and "sentinel" not in repr(result)
    api.connect.assert_not_called()


@pytest.mark.parametrize("instance,machine", [("WRONG", "lab"), ("MSSQLSERVER", "remote")])
def test_stop_on_identity_mismatch(api, monkeypatch, instance, machine):
    read = Mock(side_effect=reads(instance, machine))
    monkeypatch.setattr(api, "execute_query", read)
    result = api.plan()
    assert result["result"] is False and "identity" in result["error"]
    assert read.call_count == 1
    api.connect.return_value.close.assert_called_once()


def test_provider_error_is_sanitized_and_connection_closed(api, monkeypatch):
    read = Mock(side_effect=[reads()[0], RuntimeError("credential sentinel")])
    monkeypatch.setattr(api, "execute_query", read)
    result = api.plan()
    assert result["result"] is False and "sentinel" not in repr(result)
    assert "recommended" not in result and result["changes"] == {}
    api.connect.return_value.close.assert_called_once()
