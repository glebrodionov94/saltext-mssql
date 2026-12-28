"""Aggregate local SQL Server inventory without master-side SQL access."""
import salt.client
from salt.exceptions import SaltInvocationError

from saltext.mssql.utils import _fleet

__virtualname__ = "win_mssql"


def __virtual__():
    return __virtualname__


def _row(outcome, items=None):
    return {"timestamp": _fleet.timestamp(), "outcome": outcome, "instances": items or []}


def _response(data):
    if not isinstance(data, dict):
        return _row("failed")
    if data.get("failed") and "ret" not in data:
        return _row("missing")
    payload = data.get("ret")
    if (data.get("retcode") or data.get("success") is False or data.get("failed")
            or not isinstance(payload, dict) or payload.get("result") is not True):
        return _row("failed")
    items = _fleet.instances(payload)
    return _row("failed") if items is None else _row("success", items)


def inventory(tgt="*", expr_form="glob", timeout=30):
    """Return UTC outcomes and instance projections keyed by Minion ID.

    CLI Example:

    .. code-block:: bash

        salt-run win_mssql.inventory tgt='sql-*' timeout=15
    """
    if type(timeout) is not int or timeout < 1:
        raise SaltInvocationError("timeout must be a positive integer")
    report = {}
    if expr_form == "list":
        if isinstance(tgt, str):
            tgt = [part.strip() for part in tgt.split(",")]
        if not isinstance(tgt, list) or not tgt or not all(isinstance(x, str) and x for x in tgt):
            raise SaltInvocationError("Expected a list of Minion IDs")
        report = {host: _row("missing") for host in tgt}
    with salt.client.get_local_client(mopts=__opts__) as client:
        stream = iter(client.cmd_iter(tgt, "win_mssql.inventory", tgt_type=expr_form,
                                      timeout=timeout, yield_pub_data=True))
        publication = next(stream, None) or {}
        for host in publication.get("minions", []):
            report[host] = _row("timed_out")
        for batch in stream:
            for host, data in batch.items():
                report[host] = _response(data)
    return dict(sorted(report.items()))


def status(tgt="*", expr_form="glob", timeout=30):
    """Add healthy: at least one instance and every local probe available.

    CLI Example:

    .. code-block:: bash

        salt-run win_mssql.status tgt='sql-*'
    """
    report = inventory(tgt, expr_form, timeout)
    for row in report.values():
        row["healthy"] = None
        if row["outcome"] == "success":
            row["healthy"] = bool(row["instances"]) and all(
                item["probe_status"] == "available" for item in row["instances"]
            )
    return report


def compliance(tgt="*", expr_form="glob", timeout=30, required_version=None):
    """Require healthy probes and optionally an exact product version on all instances.

    Unknown versions yield null unless another instance proves a mismatch.
    Invalid criteria raise SaltInvocationError before contacting the fleet.

    CLI Example:

    .. code-block:: bash

        salt-run win_mssql.compliance tgt='sql-*' required_version=16.0.1000.6
    """
    if required_version is not None and not _fleet.valid_version(required_version):
        raise SaltInvocationError("required_version must contain 2-4 dotted numeric components")
    report = status(tgt, expr_form, timeout)
    for row in report.values():
        row["compliant"] = row["healthy"]
        row["compliance_reason"] = None
        if row["healthy"] is None:
            row["compliance_reason"] = row["outcome"]
        elif not row["healthy"]:
            row["compliance_reason"] = "unhealthy"
        elif required_version is not None:
            versions = {item.get("product_version") for item in row["instances"]}
            if versions - {None, required_version}:
                row.update(compliant=False, compliance_reason="version_mismatch")
            elif None in versions:
                row.update(compliant=None, compliance_reason="version_unknown")
    return report
