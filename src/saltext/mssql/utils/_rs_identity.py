"""Compare only public account labels and SMTP metadata from local native-mode WMI."""

import re

from saltext.mssql.utils import _rs_web_provider as local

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


def _host(value):
    return (
        isinstance(value, str)
        and len(value) <= 253
        and all(re.fullmatch(_LABEL, part) for part in value.split("."))
    )


def _sender(value):
    if not isinstance(value, str) or len(value) > 254:
        return False
    mailbox, _, domain = value.partition("@")
    return (
        len(mailbox) <= 64
        and all(re.fullmatch(r"[A-Za-z0-9_+-]+", part) for part in mailbox.split("."))
        and _host(domain)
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
    return {"name": name, **state}


def _preview(state, changes):
    return {
        "name": state["name"],
        "result": None if changes else True,
        "changes": changes,
        "comment": "Metadata comparison only; identities, rights and delivery are not verified",
    }


def plan(name, service, unattended, server, sender):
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
    if allow_remove is not True or not _account(expected_account):
        raise local.Refusal("Removal preview requires expected_account and allow_remove=True")
    state = inventory(name)
    old = state["unattended_account"]
    if old == "":
        return _preview(state, {})
    if old is None or old.lower() != expected_account.lower():
        raise local.Refusal("Unattended account is unknown or differs from expected_account")
    return _preview(state, {"unattended_account": {"old": old, "new": ""}})
