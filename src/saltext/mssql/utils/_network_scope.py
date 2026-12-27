"""Local product registration and firewall requirements, never rule management."""

import re
from urllib.parse import urlsplit

from saltext.mssql.utils import _fact_services
from saltext.mssql.utils import _reporting
from saltext.mssql.utils import _reporting_provider
from saltext.mssql.utils import _rs_ops_provider

_REPORTS = {"SSRS": "SQLServerReportingServices", "PBIRS": "PowerBIReportServer"}
_SSIS = re.compile(r"MsDtsServer[1-9][0-9]{1,2}", re.ASCII | re.I)


class Refusal(ValueError):
    """Static operator-facing validation messages only."""


def describe(product, service_name):
    if not isinstance(product, str) or not product.isascii():
        raise Refusal("Select SSRS, PBIRS or SSIS")
    product = product.upper()
    if product == "SSIS":
        scope = _ssis(service_name)
    elif product in _REPORTS and service_name is None:
        scope = _report(product)
    else:
        raise Refusal("Select SSRS, PBIRS or SSIS; service_name is only for SSIS")
    return {"product": product, "separate_rules": ["SQLENGINE", "BROWSER"], **scope}


def _ssis(service_name):
    if service_name is not None and (
        not isinstance(service_name, str) or not _SSIS.fullmatch(service_name)
    ):
        raise Refusal("Specify an exact local SSIS service name")
    rows = _fact_services.inventory(set(), {"IntegrationServices"})
    if any(not _SSIS.fullmatch(row["name"]) for row in rows):
        raise Refusal("Unrecognized SSIS registration")
    if service_name is not None:
        rows = [row for row in rows if row["name"].lower() == service_name.lower()]
    if len(rows) != 1:
        raise Refusal("Expected one registered SSIS service; check service_name")
    return {
        "service": rows[0]["name"],
        "status": rows[0]["state"],
        "rpc": {
            "endpoint_mapper_tcp": 135,
            "service_endpoints": "dynamic_or_policy_restricted",
            "dcom_permissions_required": True,
        },
    }


def _bindings(state, prefix):
    urls = state[prefix + "_urls"]
    if not urls:
        raise Refusal("Expected web service and portal URL reservations with explicit ports")
    bindings = []
    for value in urls:
        url = _reporting._url(value)
        parsed = urlsplit(url)
        listed = None
        if parsed.scheme == "https":
            listed = parsed.port in state[prefix + "_ports"]
        bindings.append({"url": url, "tcp_port": parsed.port, "certificate_port_listed": listed})
    return bindings


def _report(product):
    registration = _rs_ops_provider.registration(product)
    if (
        registration["installed"] is not True
        or registration["name"] != product
        or registration["service"] != _REPORTS[product]
        or registration["status"] != "running"
    ):
        raise Refusal("Expected the selected local report service to be registered and running")
    state = _reporting_provider.run(product, "read", check_ssl=True)["state"]
    if state["version"] != registration["version"]:
        raise Refusal("Reporting registration changed during inspection")
    return {
        "service": registration["service"],
        "status": registration["status"],
        "version": registration["version"],
        "bindings": {
            "web_service": _bindings(state, "report_server"),
            "portal": _bindings(state, "reports"),
        },
    }
