"""Local standalone report server setup, catalog creation and web configuration."""

from saltext.mssql.utils._reporting import apply_state as _apply

__virtualname__ = "win_mssql_reporting"


def __virtual__():
    if "win_mssql_reporting.manage" not in __salt__:
        return False, "win_mssql_reporting is unavailable"
    return __virtualname__


def installed(name, media_path, sha256, edition, accept_license=False):
    """Ensure SSRS or PBIRS is installed. No upgrade or edition change is performed."""
    return _apply(
        name, __salt__["win_mssql_reporting.install"], __opts__, name=name,
        media_path=media_path, sha256=sha256, edition=edition, accept_license=accept_license,
    )


def catalog_present(name, database="ReportServer", instance_name="MSSQLSERVER"):
    """Provision a fresh local catalog pair using native WMI-generated SQL scripts."""
    return _apply(
        name, __salt__["win_mssql_reporting.create_catalog"], __opts__, name=name,
        database=database, instance_name=instance_name,
    )


def managed(
    name, report_server_directory=None, reports_directory=None, report_server_urls=None,
    reports_urls=None, use_ssl=None, allow_disable=False, allow_wildcard=False,
):
    """Manage virtual directories and URL reservations, leaving unspecified settings intact."""
    return _apply(
        name, __salt__["win_mssql_reporting.manage"], __opts__, name=name,
        report_server_directory=report_server_directory, reports_directory=reports_directory,
        report_server_urls=report_server_urls, reports_urls=reports_urls, use_ssl=use_ssl,
        allow_disable=allow_disable, allow_wildcard=allow_wildcard,
    )
