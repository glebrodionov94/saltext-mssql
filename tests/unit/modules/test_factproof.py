"""Offline proof of SQL fact validation at the public boundary."""

import pytest

from saltext.mssql.modules import win_mssql_facts_mod as facts
from saltext.mssql.utils import _discovery
from saltext.mssql.utils import _fact_services


@pytest.mark.parametrize("source", ["registry", "server"])
@pytest.mark.parametrize("edition,code", [
    ("Standard Edition with Advanced Services", 2),
    ("Web Edition: Core-based Licensing", 2),
    ("Enterpriſe Edition", 3),
])
def test_contradictory_edition_never_grants_features(monkeypatch, source, edition, code):
    row = dict(name="LAB", product_version="16.0.1000.6", edition=edition)
    monkeypatch.setattr(_discovery, "cached_snapshot", lambda refresh: {"instances": [row]})
    monkeypatch.setattr(facts, "_read", lambda *_: (row["product_version"], edition, code))
    assert facts.features("LAB", source) == {
        "result": False, "error": "SQL version or edition unavailable or unsupported",
    }


@pytest.mark.parametrize("edition,code,full_ag", [
    ("Enterprise Edition: Core-based Licensing (64-bit)", 3, True),
    ("Express Edition with Advanced Services (64-bit)", 4, False),
])
def test_known_edition_qualifiers(monkeypatch, edition, code, full_ag):
    monkeypatch.setattr(facts, "_read", lambda *_: ("16.0.1000.6", edition, code))
    gates = facts.features()["features"]
    assert gates["availability_groups"]["supported"] is full_ag


@pytest.fixture
def services(monkeypatch):
    data = {
        "managed": [dict(ServiceName="MSSQL$APP", SQLServiceType=1)],
        "scm": [dict(Name="MSSQL$APP", State="Stopped", StartMode="Manual", ProcessId=0)],
    }
    monkeypatch.setattr(_fact_services, "_snapshot", lambda: data)
    return data


@pytest.mark.parametrize("field,value", [
    ("State", "private diagnostic"),
    ("StartMode", {"password": "private diagnostic"}),
    ("ProcessId", -1),
    ("ProcessId", 2**32),
])
def test_invalid_scm_status_is_not_returned(services, field, value, caplog):
    services["scm"][0][field] = value
    assert facts.services() == {"result": False, "error": "Local SQL service inventory unavailable"}
    assert "private diagnostic" not in caplog.text


@pytest.mark.parametrize("name,code", [
    ("MSSQLSERVER", None), ("MSSQL$APP", None), ("SQLAgent$APP", None),
    ("SQLSERVERAGENT", None), ("SQLBrowser", None), ("MSSQL$APP", 2),
])
def test_incomplete_or_conflicting_wmi_cannot_prove_absence(services, name, code):
    services["scm"][0]["Name"] = name
    services["managed"] = [] if code is None else [dict(ServiceName=name, SQLServiceType=code)]
    result = facts.services(service_type="DatabaseEngine")
    assert result == {"result": False, "error": "Local SQL service inventory unavailable"}


def test_scm_supplement_does_not_require_wmi_registration(services):
    services["scm"][0]["Name"] = "SQLWriter"
    services["managed"] = []
    assert facts.services()["services"][0]["service_type"] == "SQLWriter"


def test_ssis_scope_sees_canonical_service_type(services):
    from saltext.mssql.utils import _network_scope

    services["managed"].append(dict(ServiceName="MsDtsServer150", SQLServiceType=4))
    services["scm"].append(dict(Name="MsDtsServer150", State="Running", StartMode="Auto", ProcessId=32))
    scope = _network_scope.describe("SSIS", None)
    assert scope["service"] == "MsDtsServer150"
    assert scope["status"] == "Running"


@pytest.mark.parametrize("metadata", [
    {"status": "unavailable"}, {"installed": False}, {"status": "absent"},
])
def test_registry_failure_overrides_residual_rows(monkeypatch, metadata):
    row = dict(name="LAB", product_version="16.0.1000.6", edition="Enterprise")
    snapshot = {"instances": [row], **metadata}
    monkeypatch.setattr(_discovery, "cached_snapshot", lambda refresh: snapshot)
    assert facts.features("LAB", "registry")["result"] is False


def test_registry_rejects_nonlocal_name_before_discovery(monkeypatch):
    def unexpected(refresh):
        pytest.fail("invalid local name reached registry")

    monkeypatch.setattr(_discovery, "cached_snapshot", unexpected)
    assert facts.features(r"remote\LAB", "registry")["result"] is False


@pytest.mark.parametrize("name,code", [
    ("  ", 42), ("MSSQL$APP\nprivate diagnostic", 1), ("NewType", 2**32),
    ("SQLTELEMETRY$", None), ("MSSQL$", 1),
])
def test_invalid_service_identity_is_not_returned(services, name, code, caplog):
    services["scm"][0]["Name"] = name
    services["managed"] = [] if code is None else [dict(ServiceName=name, SQLServiceType=code)]
    assert facts.services() == {"result": False, "error": "Local SQL service inventory unavailable"}
    assert "private diagnostic" not in caplog.text
