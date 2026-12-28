"""Local standalone report server setup, catalog creation and web configuration."""

from saltext.mssql.utils._reporting import apply_state as _apply

__virtualname__ = "win_mssql_reporting"


def __virtual__():
    if "win_mssql_reporting.manage" not in __salt__:
        return False, "win_mssql_reporting is unavailable"
    return __virtualname__


def installed(name, media_path, sha256, edition, accept_license=False):
    r"""Preview setup without launching it. An existing installation is unchanged.

    .. code-block:: yaml

        reporting_setup:
          win_mssql_reporting.installed:
            - name: SSRS
            - media_path: 'D:\Media\SQLServerReportingServices.exe'
            - sha256: 'REPLACE_WITH_APPROVED_SHA256'
            - edition: Developer
            - accept_license: true
    """
    return _apply(
        name, __salt__.get("win_mssql_reporting.install"), __opts__, name=name,
        media_path=media_path, sha256=sha256, edition=edition, accept_license=accept_license,
    )


def catalog_present(name, database="ReportServer", instance_name="MSSQLSERVER"):
    """Preview generates scripts only; a matching local catalog pair is unchanged.

    .. code-block:: yaml

        reporting_catalog:
          win_mssql_reporting.catalog_present:
            - name: SSRS
            - database: ReportServer
            - instance_name: MSSQLSERVER
    """
    return _apply(
        name, __salt__.get("win_mssql_reporting.create_catalog"), __opts__, name=name,
        database=database, instance_name=instance_name,
    )


def managed(
    name, settings, allow_disable=False, allow_wildcard=False,
):
    """Preview only drift; matching directories and additive reservations are unchanged.

    .. code-block:: yaml

        reporting_web:
          win_mssql_reporting.managed:
            - name: SSRS
            - settings:
                reports_directory: Reports
    """
    return _apply(
        name, __salt__.get("win_mssql_reporting.manage"), __opts__, name=name,
        settings=settings,
        allow_disable=allow_disable, allow_wildcard=allow_wildcard,
    )
