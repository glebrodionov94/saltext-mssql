"""Local firewall scope only; no native access or network probes."""

import pytest

from saltext.mssql.modules import win_mssql_network_mod as module
from saltext.mssql.utils import _fact_services
from saltext.mssql.utils import _reporting_provider
from saltext.mssql.utils import _rs_ops_provider


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected provider call")

    monkeypatch.setattr(_fact_services, "inventory", unexpected)
    monkeypatch.setattr(_rs_ops_provider, "registration", unexpected)
    monkeypatch.setattr(_reporting_provider, "run", unexpected)


@pytest.fixture
def services(monkeypatch):
    rows = [{"name": "MsDtsServer150", "state": "Stopped"}]

    def inventory(names, types):
        assert names == set() and types == {"IntegrationServices"}
        return rows

    monkeypatch.setattr(_fact_services, "inventory", inventory)
    return rows


def test_ssis_rpc_is_not_engine_or_browser_access(services):
    data = module.firewall_scope(product="ssis")
    assert data["result"] is True and data["ready"] is None
    assert data["applied"] is False and data["changes"] == {}
    assert data["product"] == "SSIS" and data["service"] == "MsDtsServer150"
    assert data["status"] == "Stopped"
    assert data["separate_rules"] == ["SQLENGINE", "BROWSER"]
    assert data["rpc"] == {
        "endpoint_mapper_tcp": 135,
        "service_endpoints": "dynamic_or_policy_restricted",
        "dcom_permissions_required": True,
    }
    assert "bindings" not in data


def test_ssis_requires_unique_versioned_registration(services):
    services.append({"name": "MsDtsServer160", "state": "Running"})
    assert module.firewall_scope("SSIS")["result"] is False
    assert module.firewall_scope("SSIS", "msdtsserver160")["service"] == "MsDtsServer160"
    services.append(services[-1].copy())
    assert module.firewall_scope("SSIS", "MsDtsServer160")["result"] is False


@pytest.mark.parametrize("names", [[], ["SQLBrowser"], ["MsDtsServer150extra"], ["MsDtsServer160"]])
def test_ssis_never_falls_back_to_another_service(services, names):
    services[:] = [{"name": name, "state": "Running"} for name in names]
    result = module.firewall_scope("SSIS", "MsDtsServer150")
    assert result["result"] is False and "rpc" not in result
    if "MsDtsServer160" not in names:
        assert module.firewall_scope("SSIS")["result"] is False


@pytest.mark.parametrize("product, pin", [
    ("SQLENGINE", None), ("BROWSER", None), (None, None), ("SSIS", False),
    ("SSIS", "MsDtsServer*"), ("SSIS", r"host\MsDtsServer150"), ("SSRS", "MsDtsServer150"),
])
def test_invalid_target_refused_before_discovery(product, pin):
    result = module.firewall_scope(product, pin)
    assert result["result"] is False and result["changes"] == {}


@pytest.fixture
def report(monkeypatch):
    registration = {
        "name": "SSRS", "service": "SQLServerReportingServices", "installed": True,
        "status": "running", "version": "16.0.1000.1",
    }
    state = {
        "version": registration["version"], "identity": "secret",
        "report_server_urls": ["https://web.example:8443"], "report_server_ports": [8443],
        "reports_urls": ["http://+:8080", "https://portal.example:8443"], "reports_ports": [],
    }

    def read(product, operation, **options):
        assert (product, operation, options) == (registration["name"], "read", {"check_ssl": True})
        return {"state": state, "revision": "secret"}

    monkeypatch.setattr(_rs_ops_provider, "registration", lambda product: registration)
    monkeypatch.setattr(_reporting_provider, "run", read)
    return registration, state


@pytest.mark.parametrize("product, service", [
    ("SSRS", "SQLServerReportingServices"), ("PBIRS", "PowerBIReportServer"),
])
def test_reporting_separates_web_and_portal_even_on_shared_port(report, product, service):
    registration, _ = report
    registration.update(name=product, service=service)
    data = module.firewall_scope(product.lower())
    assert data["result"] is True and data["ready"] is None
    assert data["service"] == service and data["product"] == product
    assert data["bindings"] == {
        "web_service": [{"url": "https://web.example:8443", "tcp_port": 8443,
                         "certificate_port_listed": True}],
        "portal": [
            {"url": "http://+:8080", "tcp_port": 8080, "certificate_port_listed": None},
            {"url": "https://portal.example:8443", "tcp_port": 8443,
             "certificate_port_listed": False},
        ],
    }
    assert "secret" not in str(data) and "rpc" not in data


@pytest.mark.parametrize("change", [
    {"installed": False}, {"name": "PBIRS"}, {"service": "PowerBIReportServer"},
    {"status": "stopped"},
])
def test_unverified_report_registration_blocks_binding_read(report, monkeypatch, change):
    report[0].update(change)
    monkeypatch.setattr(_reporting_provider, "run", lambda *a, **kw: pytest.fail("binding read"))
    assert module.firewall_scope("SSRS")["result"] is False


@pytest.mark.parametrize("change", [
    {"version": "15.0.1000.1"}, {"reports_urls": []}, {"report_server_urls": []},
    {"reports_urls": ["https://secret@host:443"]}, {"reports_urls": ["https://example"]},
])
def test_no_partial_scope_or_default_ports(report, change):
    report[1].update(change)
    data = module.firewall_scope("SSRS")
    assert data["result"] is False and "bindings" not in data and "secret" not in str(data)


def test_ambiguous_provider_failure_is_sanitized(report, monkeypatch):
    def fail(*args, **kwargs):
        raise _reporting_provider.ProviderError("secret")

    monkeypatch.setattr(_reporting_provider, "run", fail)
    data = module.firewall_scope("SSRS")
    assert data["result"] is False and "secret" not in str(data)
