"""Read-only local report server web settings and previews."""

from saltext.mssql.utils import _rs_web
from saltext.mssql.utils import _rs_web_provider
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_web"
__load__ = [
    "info",
    "portal_application_name",
    "plan_binding",
    "plan_binding_removal",
    "plan_url_removal",
]


def __virtual__():
    if not is_windows():
        return False, "Reporting Services requires a Windows Minion"
    return __virtualname__


def info(name="SSRS"):
    """Return local native WMI directories, reservations, IPs, certificate hashes and bindings.

    No TLS probe is performed. A failed or unsupported read returns result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.info name=SSRS
    """
    try:
        return {"result": True, **_rs_web.inventory(name)}
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def portal_application_name(name="SSRS"):
    """Return the portal application ID for the local native WMI provider version.

    Return result=False on an unsupported or ambiguous provider. The ID is
    not the virtual directory and does not establish that the portal is online.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.portal_application_name name=SSRS
    """
    try:
        return {"result": True, **_rs_web.portal(name)}
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def plan_binding(name, application, ip_address, port, certificate_hash):
    """Compare one add-only TLS binding to a static IP and exact HTTPS reservation.

    Return result=None for drift, True for a match or False on refusal. No write,
    certificate validation or endpoint test. Use a public SHA-1 thumbprint only.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.plan_binding name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 certificate_hash=abababababababababababababababababababab
    """
    try:
        return _rs_web.binding(name, application, ip_address, port, certificate_hash)
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def plan_binding_removal(name, application, ip_address, port, certificate_hash, allow_remove=False):
    """Review removal of one exact, unshared local TLS binding without writing.

    Require allow_remove=True, a specific static IP, a matching HTTPS reservation
    and a public SHA-1 thumbprint. Return result=None for review or False on
    absence, conflict or refusal. Neither HTTP.sys nor effective TLS is tested.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.plan_binding_removal name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 certificate_hash=abababababababababababababababababababab allow_remove=True
    """
    try:
        return _rs_web.binding_removal(
            name, application, ip_address, port, certificate_hash, allow_remove
        )
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def plan_url_removal(name, application, url, allow_remove=False):
    """Preview one exact HTTP reservation removal without writing or testing reachability.

    Require allow_remove=True and retain another HTTP reservation on that application.
    Return result=None for drift, True if absent or False on refusal.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.plan_url_removal name=SSRS application=ReportServerWebApp url=http://localhost:8080 allow_remove=True
    """
    try:
        return _rs_web.removal(name, application, url, allow_remove)
    except Exception as exc:
        return _rs_web_provider.failure(exc)
