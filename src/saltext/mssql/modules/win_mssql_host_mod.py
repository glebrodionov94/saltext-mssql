"""Local SQL Server certificate bindings, WMI service identities and firewall rules."""

from saltext.mssql.utils import _windows_provider as _provider
from saltext.mssql.utils import _windows_settings as _settings
from saltext.mssql.utils import _connection, _operation
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_host"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_host requires a Windows Minion"
    return __virtualname__


def _message(exc):
    if isinstance(exc, (_provider.ProviderError, _settings.Refusal)):
        return str(exc)
    return "Local Windows provider failed. Check the configuration and access rights"


def _error(exc):
    return _operation.outcome("failed", _message(exc), stage="preflight", code="host_check_failed")


def _guard(test, confirm):
    if type(test) is not bool or not (test or confirm is True):
        raise _settings.Refusal("Use test=True or confirm=True")


def _credential(profile, account):
    try:
        entry = _connection.pillar_root(__pillar__)["security"]["service_accounts"][profile]
        if entry["account"].casefold() != account.casefold():
            raise ValueError
        password = entry["password"]
        if password.startswith("sdb://"):
            password = __salt__["sdb.get"](password)
        return _connection.resolved_credential(password)
    except Exception:
        raise _settings.Refusal("Check the service account and its protected Pillar or SDB profile") from None


def _activation(kind, state, result):
    """Keep runtime evidence distinct from the restart impact of a planned write."""
    if kind not in ("account", "tls"):
        return result
    changes = result.get("plan", result["changes"])
    affects_start = bool(changes) if kind == "account" else bool(
        {"thumbprint", "force_encryption"}.intersection(changes)
    )
    status = state.get("service_state")
    pending = state.get("restart_pending")
    if status == "Stopped":
        result["comment"] += ". Service stopped; check configuration on next start"
    else:
        if kind == "tls":
            result["comment"] += ". Effective TLS settings unknown"
            if affects_start and result["status"] == "applied" and status == "Running":
                pending = True
        elif pending is None:
            result["comment"] += ". Running identity unknown"
        elif pending:
            result["comment"] += ". Running identity differs from configured identity"
        else:
            result["comment"] += ". Running identity matches configured identity"
        if affects_start or pending is True:
            result["restart_required"] = True
            result["comment"] += ". Schedule a controlled service restart"
    result["restart_pending"] = pending
    return result


def _manage(kind, request, test, *, profile=None, force=False):
    before = _provider.run(kind, request)
    _settings.check_service(kind, request, before)
    changes = _settings.changes(kind, before["state"], request, force)
    if not changes:
        result = _operation.outcome("noop", "Local configuration already matches")
        return _activation(kind, before["state"], result)
    if before["admin"] is not True:
        raise _settings.Refusal("Local administrator rights required")
    password = _credential(profile, request["account"]) if profile else None
    if not test:
        try:
            receipt = _provider.run(kind, request, revision=before["revision"], password=password)
            if receipt.get("written") is not True:
                raise _provider.ProviderError("The provider did not confirm the change")
        except Exception as exc:
            target = "TLS settings and private key ACL" if kind == "tls" else f"{kind} settings"
            message = f"{_message(exc)}. Check whether the local {target} changed before retrying"
            verified = {}
            if "key_read" in changes and isinstance(exc, _provider.ProviderError) and exc.key_granted:
                verified["key_read"] = changes["key_read"]
                message += ". Private key Read grant verified; inspect before restarting"
            return _operation.outcome("uncertain", message, verified, stage="write")
        finally:
            password = None
        try:
            after = _provider.run(kind, request)
            _settings.check_service(kind, request, after, before)
            if _settings.changes(kind, after["state"], request):
                raise RuntimeError("Configuration did not converge")
        except Exception as exc:
            return _operation.outcome("uncertain", f"Inspect the local {kind} settings. Verification failed. {_message(exc)}",
                                      stage="readback", acknowledged=True)
    message = "Would change local configuration" if test else "Verified local configuration"
    if kind == "account" and not test:
        message = "WMI accepted the change and the configured identity was verified"
    result = _operation.outcome("planned" if test else "applied", message, changes)
    return _activation(kind, (before if test else after)["state"], result)


def secure_connection_info(instance_name="MSSQLSERVER"):
    """
    Return configured TLS settings and identity. Runtime TLS status is unknown.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.secure_connection_info
    """
    try:
        state = _provider.run("tls", _settings.engine(instance_name))["state"]
        return {"result": True, "restart_pending": None,
                **{k: v for k, v in state.items() if k != "key_read"}}
    except Exception as exc:
        return _error(exc)


def manage_secure_connection(
    instance_name="MSSQLSERVER", thumbprint=None, force_encryption=True, dns_names=None,
    grant_key_read=False, ensure="present", allow_disable=False, confirm=False, test=False,
):
    """
    Bind an installed machine certificate. Never restart SQL Server.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.manage_secure_connection thumbprint=abcdef0123456789abcdef0123456789abcdef01 test=True
    """
    try:
        _guard(test, confirm)
        options = _settings.tls(thumbprint, force_encryption, dns_names, grant_key_read, ensure, allow_disable)
        return _manage("tls", {**_settings.engine(instance_name), **options}, test)
    except Exception as exc:
        return _error(exc)


def service_account_info(service_type="DatabaseEngine", instance_name="MSSQLSERVER"):
    """
    Read the configured account. A running owner SID mismatch means restart_pending.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.service_account_info SQLServerAgent
    """
    try:
        request = _settings.engine(instance_name, service_type)
        snapshot = _provider.run("account", request)
        _settings.check_service("account", request, snapshot)
        current = snapshot["state"]
        return {"result": True, **{k: v for k, v in current.items() if k != "certificate"}}
    except Exception as exc:
        return _error(exc)


def manage_service_account(
    service_type, account, instance_name="MSSQLSERVER", password_profile=None,
    force=False, confirm=False, test=False,
):
    r"""
    Set an identity using SQL Server WMI. Only a protected profile may supply a password.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.manage_service_account DatabaseEngine 'EXAMPLE\sqlsvc$' test=True
    """
    try:
        _guard(test, confirm)
        request = _settings.engine(instance_name, service_type)
        request.update(_settings.account_options(request["service"], account, password_profile, force))
        return _manage("account", request, test, profile=password_profile, force=force)
    except Exception as exc:
        return _error(exc)


def firewall_info(name):
    """
    Inspect a local rule owned by saltext-mssql.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.firewall_info erp-engine
    """
    try:
        request = {"rule": _settings.rule_id(name)}
        state = _provider.run("firewall", request)["state"]
        return {"result": True, "rule": _settings.firewall_state(state)}
    except Exception as exc:
        return _error(exc)


def manage_firewall(
    name, instance_name="MSSQLSERVER", feature="SQLENGINE", port=None, remote_addresses=None,
    profiles=None, allow_any=False, ensure="present", allow_drop=False, confirm=False, test=False,
):
    """
    Manage one scoped inbound SQL service rule in the local persistent store.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_host.manage_firewall erp-engine remote_addresses='["192.0.2.0/24"]' test=True
    """
    try:
        _guard(test, confirm)
        if ensure == "present":
            request = _settings.firewall(
                name, instance_name, feature, port, remote_addresses, profiles, allow_any
            )
        elif ensure == "absent" and allow_drop is True:
            request = {"rule": _settings.rule_id(name), "present": False}
        else:
            raise _settings.Refusal("Use present or absent with allow_drop=True")
        return _manage("firewall", request, test)
    except Exception as exc:
        return _error(exc)
