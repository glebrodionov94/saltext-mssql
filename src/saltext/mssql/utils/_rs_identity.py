"""Local identity comparisons and guarded unattended entry removal."""

import ipaddress
import json
import os
import re
import subprocess
import uuid

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _rs_web_provider as local
from saltext.mssql.utils._platform import require_windows

_PROPERTIES = {
    "service_actual": "WindowsServiceIdentityActual",
    "service_configured": "WindowsServiceIdentityConfigured",
    "unattended_account": "UnattendedExecutionAccount",
    "send_using_smtp_server": "SendUsingSMTPServer",
    "smtp_server": "SMTPServer",
    "sender_email_address": "SenderEmailAddress",
}
_SCRIPT = r"""
$data = @{}
foreach ($field in $request.properties) {
    if (!$c.PSObject.Properties[$field]) { exit 1 }
    $data[$field] = $c.$field
}
ConvertTo-Json -InputObject $data -Compress
"""
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"


def _account(value):
    return isinstance(value, str) and re.fullmatch(
        r"(?:(?:[\w.-]{1,63}|NT SERVICE|NT AUTHORITY)\\[\w.-]{1,128}\$?"
        r"|LocalSystem|NT AUTHORITY\\(?:LOCAL SERVICE|NETWORK SERVICE))",
        value,
        re.IGNORECASE,
    )


def _host(value, *, allow_ipv4=True):
    if not isinstance(value, str) or len(value) > 253:
        return False
    labels = value.split(".")
    if not all(re.fullmatch(_LABEL, part) for part in labels):
        return False
    # Do not let abbreviated, octal or hex addresses pass as DNS names.
    if all(re.fullmatch(r"[0-9]+|0[xX][0-9a-fA-F]+", part) for part in labels):
        if not allow_ipv4:
            return False
        try:
            return str(ipaddress.IPv4Address(value)) == value
        except ValueError:
            return False
    return True


def _sender(value):
    if not isinstance(value, str) or len(value) > 254:
        return False
    mailbox, _, domain = value.partition("@")
    return (
        len(mailbox) <= 64
        and all(re.fullmatch(r"[A-Za-z0-9_+-]+", part) for part in mailbox.split("."))
        and _host(domain, allow_ipv4=False)
    )


def inventory(name):
    name = local.product(name)
    data = local.read(name, list(_PROPERTIES.values()), _SCRIPT)
    state = {key: data[field] for key, field in _PROPERTIES.items()}
    for key, value in state.items():
        if key == "send_using_smtp_server":
            if type(value) is not bool:
                raise ValueError
        elif value not in (None, ""):
            check = {"smtp_server": _host, "sender_email_address": _sender}.get(key, _account)
            if not check(value):
                raise ValueError
    settings = {}
    actual = state["service_actual"]
    if actual and actual.lower() == (state["service_configured"] or "").lower():
        settings["service_account"] = actual
    if state["unattended_account"]:
        settings["unattended_account"] = state["unattended_account"]
    if state["send_using_smtp_server"] and state["smtp_server"] and state["sender_email_address"]:
        settings.update(smtp_server=state["smtp_server"], sender_email_address=state["sender_email_address"])
    return {"name": name, "settings": settings, **state}


def _preview(state, changes):
    return _operation.outcome(
        "planned" if changes else "noop",
        "Metadata comparison only; identities, rights and delivery are not verified",
        changes, kind="comparison", name=state["name"],
    )


def plan(name, settings):
    keys = ("service_account", "unattended_account", "smtp_server", "sender_email_address")
    if (not isinstance(settings, dict) or settings.keys() - set(keys)
            or any(value is None for value in settings.values())):
        raise local.Refusal("Provide only supported, non-null identity settings")
    service, unattended, server, sender = (settings.get(k) for k in keys)
    if all(value is None for value in (service, unattended, server, sender)):
        raise local.Refusal("Specify at least one account or the SMTP pair")
    if any(value is not None and not _account(value) for value in (service, unattended)):
        raise local.Refusal("Use a simple Windows account name without credentials")
    desired = {}
    if server is not None or sender is not None:
        if not _host(server) or not _sender(sender):
            raise local.Refusal("Specify both a bare SMTP host and a simple sender address")
        desired.update(send_using_smtp_server=True, smtp_server=server, sender_email_address=sender)
    state = inventory(name)
    if service is not None:
        current = state["service_actual"]
        configured = state["service_configured"]
        if not current or not configured or current.lower() != configured.lower():
            raise local.Refusal("Resolve missing or inconsistent service identities before planning")
        desired["service_account"] = service
    if unattended is not None:
        desired["unattended_account"] = unattended
    changes = {}
    for key, new in desired.items():
        old = state["service_actual" if key == "service_account" else key]
        if old is None:
            raise local.Refusal("Requested metadata is unknown; inspect the local provider")
        if key in ("sender_email_address", "send_using_smtp_server"):
            same = old == new
        else:
            same = old.lower() == new.lower()
        if not same:
            changes[key] = {"old": old, "new": new}
    return _preview(state, changes)


def removal(name, expected_account, allow_remove):
    return dict(remove(name, expected_account, allow_remove, False, True), kind="preview")


_FIELDS = ["InstallationID", "IsInitialized", "UnattendedExecutionAccount"]
_GUARD = r"""
$method = 'RemoveUnattendedExecutionAccount'
$schema = Get-CimClass -Namespace $ns -ClassName MSReportServer_ConfigurationSetting
if ($method -notin @($schema.CimClassMethods | ForEach-Object Name) -or
    $c.IsInitialized -isnot [bool] -or !$c.IsInitialized -or
    $c.UnattendedExecutionAccount -isnot [string] -or
    $c.InstallationID -isnot [string] -or [guid]$c.InstallationID -eq [guid]::Empty) { exit 1 }
"""
_SNAPSHOT = _GUARD + r"""
@{version=$versions[0].Name; installation=$c.InstallationID;
  account=$c.UnattendedExecutionAccount} | ConvertTo-Json -Compress
"""
_REMOVE = _GUARD + r"""
if ($request.version -cne $versions[0].Name -or
    ![string]::Equals($request.installation, $c.InstallationID, [StringComparison]::Ordinal) -or
    ![string]::Equals($request.account, $c.UnattendedExecutionAccount, [StringComparison]::Ordinal) -or
    !$c.UnattendedExecutionAccount) { exit 1 }
$out = Invoke-CimMethod -InputObject $c -MethodName $method
if ($out.HRESULT -isnot [int] -or $out.HRESULT -ne 0) { exit 1 }
if ($out.PSObject.Properties['ReturnValue'] -and
    (($out.ReturnValue -isnot [int] -and $out.ReturnValue -isnot [uint32]) -or
     $out.ReturnValue -ne 0)) { exit 1 }
[Console]::Write('removed')
"""


def _snapshot(name):
    data = local.read(name, _FIELDS, _SNAPSHOT)
    if set(data) != {"version", "installation", "account"}:
        raise ValueError
    version = data["version"]
    if not re.fullmatch(r"v[1-9][0-9]+", version) or int(version[1:]) < 14:
        raise ValueError
    if not uuid.UUID(data["installation"]).int:
        raise ValueError
    if data["account"] != "" and not _account(data["account"]):
        raise ValueError
    return data


def _remove_once(name, before):
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    request = {"product": name, "properties": _FIELDS, **before}
    proc = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", local._HEADER + _REMOVE],
        input=json.dumps(request).encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=45,
    )
    return proc.stdout == b"removed"


def _readback(name, before):
    try:
        after = _snapshot(name)
        if after == dict(before, account=""):
            return "absent"
        if after == before:
            return "unchanged"
        if _account(after["account"]) and after == dict(before, account=after["account"]):
            return "unexpected"
    except Exception:
        pass
    return "unknown"


def remove(name, expected_account, allow_remove, confirm, test):
    name = local.product(name)
    if allow_remove is not True or not _account(expected_account):
        raise local.Refusal("Removal requires expected_account and allow_remove=True")
    if type(test) is not bool or type(confirm) is not bool or not (test or confirm):
        raise local.Refusal("Use test=True for preview or confirm=True to apply")
    before = _snapshot(name)
    old = before["account"]
    if old == "":
        return _operation.outcome("noop", "Unattended entry absent", name=name, readback="absent")
    if old.lower() != expected_account.lower():
        raise local.Refusal("Unattended account is unknown or differs from expected_account")
    changes = {"unattended_account": {"old": old, "new": ""}}
    if test:
        return _operation.outcome("planned", "Would remove unattended entry", changes, name=name)
    try:
        acknowledged = _remove_once(name, before)
    except Exception:
        acknowledged = False
    observed = _readback(name, before)
    if not acknowledged or observed != "absent":
        message = f"Removal failed or unverified; readback: {observed}. Inspect before retrying"
        return _operation.outcome(
            "partial" if observed == "absent" else "uncertain", message,
            changes if observed == "absent" else {}, name=name, readback=observed,
            acknowledged=acknowledged, code="removal_unverified", stage="readback",
        )
    return _operation.outcome("applied", "Unattended entry removed and verified", changes,
                              name=name, readback=observed, acknowledged=True)
