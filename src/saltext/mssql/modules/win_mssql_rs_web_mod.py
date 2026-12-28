"""Read-only local report server web settings and previews."""

from saltext.mssql.utils import _reporting
from saltext.mssql.utils import _rs_web
from saltext.mssql.utils import _rs_web_provider
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_web"
__load__ = [
    "info",
    "certificates",
    "portal_application_name",
    "plan_binding",
    "plan_binding_replacement",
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
    The item.settings mapping is for reporting.manage, not a binding or SSL policy.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.info name=SSRS
    """
    try:
        state = _rs_web.inventory(name)
        return _reporting.item(state["name"], state, _rs_web.web_settings(state))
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

    Return status=planned for drift, status=noop for a match or result=False on refusal. No write,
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
    and a public SHA-1 thumbprint. Return status=planned for review or False on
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
    Return status=planned for drift, status=noop if absent or result=False on refusal.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.plan_url_removal name=SSRS application=ReportServerWebApp url=http://localhost:8080 allow_remove=True
    """
    try:
        return _rs_web.removal(name, application, url, allow_remove)
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def certificates(name="SSRS"):
    """Return items with id.certificate_hash and screening flags in state.

    Return result=False on read errors. A candidate has a private key, is
    time-valid, has explicit server authentication EKU and passes basic
    constraints and signature usage screening. No key access, chain,
    endpoint identity or effective TLS is verified.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.certificates name=SSRS
    """
    try:
        data = _rs_web.certificates(name)
        scope = {"name": data["name"]}
        items = [
            dict(id={"certificate_hash": row["certificate_hash"]}, scope=scope, settings={},
                 state={k: v for k, v in row.items() if k != "certificate_hash"})
            for row in data["certificates"]
        ]
        return dict(result=True, scope=scope, items=items, tls_verified=data["tls_verified"])
    except Exception as exc:
        return _rs_web_provider.failure(exc)



def plan_binding_replacement(
    name,
    application,
    ip_address,
    port,
    old_certificate_hash,
    new_certificate_hash,
    allow_replace=False,
):
    """Review a local TLS certificate change; never write or probe an endpoint.

    Require allow_replace=True and distinct public SHA-1 thumbprints. Return
    status=planned for an exact old binding, status=noop for the desired binding or
    result=False on refusal. Local WMI cannot establish exclusive HTTP.sys ownership.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_web.plan_binding_replacement name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 old_certificate_hash=abababababababababababababababababababab new_certificate_hash=cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd allow_replace=True
    """
    try:
        return _rs_web.binding_replacement(
            name,
            application,
            ip_address,
            port,
            old_certificate_hash,
            new_certificate_hash,
            allow_replace,
        )
    except Exception as exc:
        return _rs_web_provider.failure(exc)
