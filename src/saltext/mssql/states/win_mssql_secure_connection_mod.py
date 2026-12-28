"""Manage SQL Server TLS configuration without a service restart."""

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_secure_connection"
_FUNCTION = "win_mssql_host.manage_secure_connection"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(
    name, thumbprint, force_encryption=True, dns_names=None, grant_key_read=False, allow_disable=False,
):
    """Use the SQL instance name and the thumbprint of an installed machine certificate."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=name, thumbprint=thumbprint,
        force_encryption=force_encryption, dns_names=dns_names, grant_key_read=grant_key_read,
        allow_disable=allow_disable,
    )


def absent(name, allow_disable=False):
    """Unbind the certificate and disable forced encryption with explicit opt-in."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=name, ensure="absent",
        allow_disable=allow_disable,
    )
