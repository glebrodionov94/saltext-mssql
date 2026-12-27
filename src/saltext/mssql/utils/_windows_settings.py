"""Validation and comparisons for the Windows SQL Server configuration modules."""

import ipaddress
import re

from saltext.mssql.utils._discovery import discover_instances

_SERVICES = {
    "databaseengine": ("MSSQLSERVER", "MSSQL"),
    "sqlserveragent": ("SQLSERVERAGENT", "SQLAgent"),
    "search": ("MSSQLFDLauncher", "MSSQLFDLauncher"),
    "sqlserverbrowser": ("SQLBrowser", None),
    "analysisservices": ("MSSQLServerOLAPService", "MSOLAP"),
}
_PROFILES = {"Domain", "Private", "Public"}


class Refusal(ValueError):
    """An operator-facing validation message, never raw provider input."""


def instance(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_$-]{1,16}", name):
        raise Refusal("Invalid local SQL instance name")
    return name.upper()


def service_name(instance_name, service_type):
    kind = str(service_type).lower()
    if kind not in _SERVICES:
        raise Refusal("Unsupported SQL service type")
    default, prefix = _SERVICES[kind]
    if instance_name == "MSSQLSERVER" or prefix is None:
        return default
    return prefix + "$" + instance_name


def engine(name, service_type="DatabaseEngine"):
    name = instance(name)
    if str(service_type).lower() not in ("databaseengine", "sqlserveragent", "search", "sqlserverbrowser"):
        raise Refusal("Use DatabaseEngine, SQLServerAgent, Search or SQLServerBrowser")
    matches = [item for item in discover_instances() if item["name"].upper() == name]
    if len(matches) != 1 or not re.fullmatch(r"MSSQL\d+\.[^\\/\x00]+", matches[0]["instance_id"], re.I):
        raise Refusal("Specify a discovered local SQL Server instance")
    return {
        "instance": name, "id": matches[0]["instance_id"],
        "service": service_name(name, service_type),
        "engine": str(service_type).lower() == "databaseengine",
    }


def tls(thumbprint, force_encryption, dns_names, grant_key_read, ensure, allow_disable):
    if any(type(flag) is not bool for flag in (force_encryption, grant_key_read, allow_disable)):
        raise Refusal("force_encryption, grant_key_read and allow_disable must be booleans")
    if ensure not in ("present", "absent"):
        raise Refusal("ensure must be present or absent")
    if (ensure == "absent" or not force_encryption) and allow_disable is not True:
        raise Refusal("Disabling forced encryption or unbinding requires allow_disable=True")
    if ensure == "absent":
        if thumbprint is not None or grant_key_read or dns_names is not None:
            raise Refusal("Omit certificate options when removing the binding")
        return dict(thumbprint="", force_encryption=False, dns_names=[], grant_key_read=False)
    if not isinstance(thumbprint, str):
        raise Refusal("Specify a certificate thumbprint")
    thumbprint = thumbprint.replace(" ", "").replace("\u200e", "").lower()
    if not re.fullmatch("[0-9a-f]{40}", thumbprint):
        raise Refusal("Expected a 40-character hexadecimal certificate thumbprint")
    if dns_names is None:
        dns_names = []
    if not isinstance(dns_names, (list, tuple)) or any(
        not isinstance(host, str) or len(host) > 253 or any(
            not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in host.split(".")
        )
        for host in dns_names
    ):
        raise Refusal("dns_names must be a list of explicit DNS names")
    return dict(thumbprint=thumbprint, force_encryption=force_encryption,
                dns_names=list(dns_names), grant_key_read=grant_key_read)


def account_options(service, account, password_profile, force):
    if type(force) is not bool:
        raise Refusal("force must be a boolean")
    if not isinstance(account, str) or not re.fullmatch(
        r"(?:[a-zA-Z0-9_.-]+|NT SERVICE)\\[a-zA-Z0-9_.-]+\$?[a-zA-Z0-9_.-]*", account, re.I
    ):
        raise Refusal("Use DOMAIN\\account, DOMAIN\\gmsa$ or NT SERVICE\\service")
    domain, username = account.split("\\")
    virtual = domain.upper() == "NT SERVICE"
    if virtual and username.casefold() != service.casefold():
        raise Refusal("A virtual account must match the selected service")
    gmsa = not virtual and username.endswith("$")
    if virtual or gmsa:
        if password_profile is not None or force:
            raise Refusal("Virtual accounts and gMSAs do not accept password profiles or force")
    elif not isinstance(password_profile, str) or not re.fullmatch(r"[\w.-]+", password_profile):
        raise Refusal("A regular service identity requires a named password_profile")
    return {"account": account, "gmsa": gmsa}


def rule_id(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", name):
        raise Refusal("Use an explicit firewall rule ID without wildcards")
    return "saltext-mssql-" + name


def _networks(values, allow_any):
    if not isinstance(values, (list, tuple)) or not values:
        raise Refusal("Specify a nonempty remote_addresses list")
    result = set()
    for value in values:
        if not isinstance(value, str) or "%" in value:
            raise Refusal("Specify IP addresses or CIDR networks")
        if value.casefold() == "any":
            if allow_any is not True or len(values) != 1:
                raise Refusal("Any requires allow_any=True and no other addresses")
            return ["Any"]
        network = ipaddress.ip_network(value, strict=True)
        if network.prefixlen == 0:
            raise Refusal("Use Any with allow_any=True for an unrestricted rule")
        result.add(str(network.network_address) if network.num_addresses == 1 else str(network))
    return sorted(result)


def firewall(name, instance_name, feature, port, remote_addresses, profiles, allow_any):
    request = {"rule": rule_id(name), "present": True}
    instance_name = instance(instance_name)
    feature = str(feature).upper()
    if feature == "BROWSER":
        if port is not None and (type(port) is not int or port != 1434):
            raise Refusal("SQL Browser uses UDP 1434")
        service, protocol, port = "SQLBrowser", "UDP", 1434
    elif feature in ("SQLENGINE", "AS"):
        kind = "DatabaseEngine" if feature == "SQLENGINE" else "AnalysisServices"
        service, protocol = service_name(instance_name, kind), "TCP"
        if port is None and instance_name == "MSSQLSERVER":
            port = 1433 if feature == "SQLENGINE" else 2383
        if type(port) is not int or not 1 <= port <= 65535:
            raise Refusal("Specify a fixed TCP port from 1 to 65535 for this instance")
    else:
        raise Refusal("Supported firewall features are SQLENGINE, AS and BROWSER")
    if profiles is None:
        profiles = ["Domain"]
    if not isinstance(profiles, (list, tuple)) or not profiles or any(
        not isinstance(v, str) or v.title() not in _PROFILES for v in profiles
    ):
        raise Refusal("Specify firewall profiles from Domain, Private and Public")
    request.update(service=service, protocol=protocol, port=port,
                   remote_addresses=_networks(remote_addresses, allow_any),
                   profiles=sorted({v.title() for v in profiles}))
    return request


def firewall_state(state):
    if state is None:
        return None
    current = dict(state)
    current["profiles"] = sorted(_PROFILES if current["profiles"] == ["Any"] else current["profiles"])
    current["protocol"] = {"6": "TCP", "17": "UDP"}.get(current["protocol"], current["protocol"])
    try:
        current["port"] = int(current["port"])
        current["remote_addresses"] = _networks(current["remote_addresses"], True)
    except ValueError:
        # Windows can also represent existing filters as port ranges or address keywords.
        pass
    return current


def changes(kind, state, request, force=False):
    if kind == "firewall":
        old = firewall_state(state)
        new = None
        if request["present"]:
            new = {k: v for k, v in request.items() if k not in ("rule", "present")}
            new["enabled"] = True
            if old and old["service"].casefold() == new["service"].casefold():
                old["service"] = new["service"]
        return {} if old == new else {"rule": {"old": old, "new": new}}
    if kind == "account":
        if state["account"].casefold() != request["account"].casefold():
            return {"account": {"old": state["account"], "new": request["account"]}}
        return {"password_refresh": True} if force else {}
    if (type(state["strict"]) is not bool or type(state["force_encryption"]) is not bool
            or (request["thumbprint"] and type(state["key_read"]) is not bool)):
        raise Refusal("Incomplete TLS or key access evidence")
    if state["strict"]:
        raise Refusal("Strict encryption is outside the scope of this state")
    result = {
        key: {"old": state[key], "new": request[key]}
        for key in ("thumbprint", "force_encryption") if state[key] != request[key]
    }
    if request["thumbprint"] and state["key_read"] is not True:
        if not request["grant_key_read"]:
            raise Refusal("Pre-grant private key Read access or specify grant_key_read=True")
        result["key_read"] = {"old": False, "new": True}
    return result


def check_service(kind, request, snapshot, before=None):
    """Bind every read to the selected service and preserve unmanaged prerequisites."""
    if kind not in ("account", "tls"):
        return
    state = snapshot["state"]
    if kind == "account" and state["service"].casefold() != request["service"].casefold():
        raise Refusal("Windows service does not match the selected SQL service")
    if before is not None:
        field = "certificate" if kind == "account" else "account"
        if (state[field].casefold() != before["state"][field].casefold()
                or snapshot.get("guard") != before.get("guard")):
            raise Refusal("SQL service or prerequisites changed during verification")
