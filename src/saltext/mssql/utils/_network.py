"""Local SQL Server registry adapter and network policy checks."""

import re
from contextlib import ExitStack
from ipaddress import ip_address

from saltext.mssql.utils import _discovery
from saltext.mssql.utils import _operation
from saltext.mssql.utils import _platform


class Refusal(ValueError):
    """Only constant, operator-safe diagnostics may cross the loader boundary."""


def _open(path):
    import winreg

    return winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                          winreg.KEY_READ | winreg.KEY_WOW64_64KEY)


def _value(key, name, *, number=False):
    import winreg

    value, kind = winreg.QueryValueEx(key, name)
    if kind != (winreg.REG_DWORD if number else winreg.REG_SZ):
        raise Refusal("Unexpected network registry value type")
    return value


def _flag(key, name):
    value = _value(key, name, number=True)
    if value not in (0, 1):
        raise Refusal("Unexpected network registry flag")
    return bool(value)


def _ports(value, *, dynamic=False):
    if dynamic and value == "0":
        return value
    if not isinstance(value, str) or len(value) > 2047:
        raise Refusal("Expected a TCP port list")
    ports = value.split(",")
    if (dynamic and len(ports) != 1) or len(set(ports)) != len(ports) or any(
        not re.fullmatch(r"[1-9][0-9]{0,4}", p) or int(p) > 65535 for p in ports
    ):
        raise Refusal("Expected unique TCP ports from 1 through 65535")
    return value


def _pipe(value):
    prefix = "\\\\.\\pipe\\"
    if (not isinstance(value, str) or len(value) > 256 or not value.lower().startswith(prefix)
            or any(not re.fullmatch(r"[A-Za-z0-9_$-]+", part)
                   for part in value[len(prefix):].split("\\"))):
        raise Refusal("Expected a local SQL named pipe with simple components")
    return value


def _bindings(path, tcp, *, strict=False):
    import winreg

    groups = {}
    for i in range(winreg.QueryInfoKey(tcp)[0]):
        name = winreg.EnumKey(tcp, i)
        if not re.fullmatch(r"IP(All|[1-9][0-9]*)", name):
            if strict and name.casefold().startswith("ip"):
                raise Refusal("Unrecognized TCP IP group in local configuration")
            continue
        if name in groups:
            raise Refusal("Binding enumeration changed; retry inventory")
        with _open(path + "\\" + name) as key:
            row = {"tcp_port": _value(key, "TcpPort"),
                   "dynamic_ports": _value(key, "TcpDynamicPorts")}
            if row["tcp_port"]:
                _ports(row["tcp_port"])
            if row["dynamic_ports"]:
                _ports(row["dynamic_ports"], dynamic=True)
            if name != "IPAll":
                address = ip_address(_value(key, "IpAddress"))
                scope = getattr(address, "scope_id", None)
                if scope and not re.fullmatch(r"[0-9]+", scope):
                    raise Refusal("Expected a numeric IPv6 scope ID")
                row.update(ip_address=str(address), address_family=f"IPv{address.version}",
                           active=_flag(key, "Active"), enabled=_flag(key, "Enabled"))
            groups[name] = row
    if "IPAll" not in groups:
        raise Refusal("Missing IPAll configuration")
    return groups


def inventory(instance_name, *, standalone=False):
    _platform.require_windows()
    try:
        _discovery.windows_instance(instance_name)
    except ValueError:
        raise Refusal("Specify one local SQL Server instance name") from None
    instances = _discovery.discover_instances()
    matches = [item for item in instances
               if item["name"].casefold() == instance_name.casefold()]
    if len(matches) != 1:
        raise Refusal("Expected exactly one matching local SQL Server instance")
    item = matches[0]
    ident = item["instance_id"]
    if not isinstance(ident, str) or not re.fullmatch(
        r"MSSQL[0-9]+\.[A-Za-z0-9_$-]+", ident, re.ASCII | re.I
    ):
        raise Refusal("Invalid SQL Server registry instance ID")
    if standalone and sum(i["instance_id"].casefold() == ident.casefold() for i in instances) != 1:
        raise Refusal("Ambiguous SQL Server registry instance ID")
    root = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{ident}"
    network = root + r"\MSSQLServer\SuperSocketNetLib"
    if standalone:
        try:
            with _open(root + r"\Cluster"):
                raise Refusal("Cluster instance plans are unsupported")
        except FileNotFoundError:
            pass
    with _open(root + r"\Setup") as key:
        edition = _value(key, "Edition")
        version = _value(key, "PatchLevel")
    if not re.fullmatch(r"1[4-7](?:\.[0-9]+){3}", version) or not re.fullmatch(
        r"(Standard|Enterprise|Web|Developer|Evaluation|Express) Edition", edition, re.I | re.ASCII
    ):
        raise Refusal("Unrecognized SQL Server setup version or edition")
    if ident.partition(".")[0].upper() != "MSSQL" + version.partition(".")[0]:
        raise Refusal("Instance ID and setup version do not match")
    with _open(network + r"\Tcp") as key:
        tcp = {"enabled": _flag(key, "Enabled"),
               "listen_on_all_ips": _flag(key, "ListenOnAllIPs"),
               "keep_alive_ms": _value(key, "KeepAlive", number=True),
               "bindings": _bindings(network + r"\Tcp", key, strict=standalone)}
    with _open(network + r"\Np") as key:
        pipes = {"enabled": _flag(key, "Enabled"), "pipe_name": _pipe(_value(key, "PipeName"))}
    with _open(network + r"\Sm") as key:
        memory = {"enabled": _flag(key, "Enabled")}
    tcp.update(name="TcpIp", short_name="Tcp", display_name="TCP/IP")
    pipes.update(name="NamedPipes", short_name="Np", display_name="Named Pipes")
    memory.update(name="SharedMemory", short_name="Sm", display_name="Shared Memory")
    return {"instance_name": item["name"], "instance_id": ident,
            "edition": edition, "version": version,
            "protocols": {"tcp": tcp, "named_pipes": pipes, "shared_memory": memory}}


def _fields(settings, allowed):
    if not isinstance(settings, dict) or not settings or settings.keys() - allowed:
        raise Refusal("Expected a non-empty mapping of supported settings")


def _binding_options(options, listen_all):
    fields = {"tcp_port", "use_dynamic_port"}
    if not listen_all:
        fields.update(("enabled", "ip_address"))
    _fields(options, fields)
    changes = {}
    if not listen_all:
        address = options.get("ip_address")
        if not isinstance(address, str) or len(options) == 1:
            raise Refusal("Pin the current ip_address and specify enabled or a port mode")
        try:
            ip_address(address)
        except ValueError:
            raise Refusal("Pin a valid ip_address") from None
        if "enabled" in options:
            if type(options["enabled"]) is not bool:
                raise Refusal("enabled must be a boolean")
            changes["enabled"] = options["enabled"]
    if "use_dynamic_port" in options:
        if options["use_dynamic_port"] is not True or "tcp_port" in options:
            raise Refusal("Use either use_dynamic_port: true or tcp_port")
        changes.update(tcp_port="", dynamic_ports="0")
    elif "tcp_port" in options:
        port = options["tcp_port"]
        changes.update(tcp_port=_ports(str(port) if type(port) is int else port), dynamic_ports="")
    return changes


def _binding(row, options, listen_all):
    changes = _binding_options(options, listen_all)
    if not listen_all:
        if str(ip_address(options["ip_address"])) != row["ip_address"]:
            raise Refusal("Pin the current ip_address and specify enabled or a port mode")
        if not row["active"]:
            raise Refusal("Cannot target an inactive address")
    if "use_dynamic_port" in options and row["dynamic_ports"]:
        changes["dynamic_ports"] = row["dynamic_ports"]
    return changes


def validate(settings, *, allowed=None, per_ip=False):
    """Reject malformed requests before inventory; defer current-value checks."""
    _fields(settings, allowed or {"keep_alive_ms", "pipe_name", "listen_on_all_ips", "bindings"})
    if "keep_alive_ms" in settings:
        _keep_alive(settings["keep_alive_ms"])
    if "pipe_name" in settings:
        _pipe(settings["pipe_name"])
    if "listen_on_all_ips" in settings and type(settings["listen_on_all_ips"]) is not bool:
        raise Refusal("listen_on_all_ips must be a boolean")
    if "bindings" in settings:
        bindings = settings["bindings"]
        if not isinstance(bindings, dict) or not bindings:
            raise Refusal("Expected non-empty bindings")
        for name, options in bindings.items():
            if not isinstance(name, str) or not re.fullmatch(r"IP(All|[1-9][0-9]*)", name):
                raise Refusal("Invalid binding group")
            if per_ip and name == "IPAll":
                raise Refusal("Only IPn bindings are writable")
            _binding_options(options, name == "IPAll")


def _binding_diff(tcp, settings):
    listen_all = settings.get("listen_on_all_ips", tcp["listen_on_all_ips"])
    if type(listen_all) is not bool:
        raise Refusal("listen_on_all_ips must be a boolean")
    changes = {}
    if listen_all != tcp["listen_on_all_ips"]:
        changes["tcp.listen_on_all_ips"] = {"old": tcp["listen_on_all_ips"], "new": listen_all}
    groups = tcp["bindings"].copy()
    if "bindings" in settings:
        _fields(settings["bindings"], set(groups))
        for name, options in settings["bindings"].items():
            if (name == "IPAll") != listen_all:
                raise Refusal("Binding group does not match the requested listen_on_all_ips mode")
            row = groups[name]
            desired = _binding(row, options, listen_all)
            groups[name] = {**row, **desired}
            for field, value in desired.items():
                if value != row[field]:
                    changes[f"tcp.bindings.{name}.{field}"] = {"old": row[field], "new": value}
    if listen_all:
        selected = [groups["IPAll"]]
    else:
        selected = [row for name, row in groups.items()
                    if name != "IPAll" and row["active"] and row["enabled"]]
    if not selected or any(bool(row["tcp_port"]) == bool(row["dynamic_ports"]) for row in selected):
        raise Refusal("Require at least one selected binding and one port mode per selected group")
    return changes


def _keep_alive(value):
    if type(value) is not int or not 0 <= value <= 2147483647:
        raise Refusal("keep_alive_ms must be an integer in 0..2147483647")
    return value


def diff(protocols, settings):
    _fields(settings, {"keep_alive_ms", "pipe_name", "listen_on_all_ips", "bindings"})
    tcp = protocols["tcp"]
    changes = {}
    if settings.keys() & {"bindings", "listen_on_all_ips"}:
        changes = _binding_diff(tcp, settings)
    if "keep_alive_ms" in settings:
        value = _keep_alive(settings["keep_alive_ms"])
        if value != tcp["keep_alive_ms"]:
            changes["tcp.keep_alive_ms"] = {"old": tcp["keep_alive_ms"], "new": value}
    if "pipe_name" in settings:
        old = protocols["named_pipes"]["pipe_name"]
        new = _pipe(settings["pipe_name"])
        if old.casefold() != new.casefold():
            changes["named_pipes.pipe_name"] = {"old": old, "new": new}
    return changes


def binding_plan(current, bindings, instance_id):
    """Narrow the advisory plan to existing per-address configuration only."""
    if current["instance_id"] != instance_id:
        raise Refusal("Pin the registered instance_id from network inventory")
    tcp = current["protocols"]["tcp"]
    if not tcp["enabled"] or tcp["listen_on_all_ips"]:
        raise Refusal("Require enabled TCP with ListenOnAllIPs already disabled")
    changes = _binding_diff(tcp, {"bindings": bindings})
    groups = tcp["bindings"]
    previous = {}
    for name in bindings:
        row = groups[name]
        if sum(item.get("ip_address") == row["ip_address"] for item in groups.values()) != 1:
            raise Refusal("Ambiguous TCP binding address")
        previous[name] = {key: row[key] for key in (
            "ip_address", "enabled", "tcp_port", "dynamic_ports"
        )}
    instance = current["instance_name"]
    service = "MSSQLSERVER" if instance.upper() == "MSSQLSERVER" else "MSSQL$" + instance
    rollback = {"instance_name": instance, "instance_id": instance_id, "bindings": previous}
    return {"instance_name": instance, "instance_id": instance_id, "service_name": service,
            "changes": changes, "rollback": rollback if changes else {},
            "restart_required_if_applied": bool(changes)}


_VALUES = {"enabled": "Enabled", "tcp_port": "TcpPort", "dynamic_ports": "TcpDynamicPorts"}


def _check_handle(key, row):
    if (str(ip_address(_value(key, "IpAddress"))) != row["ip_address"]
            or not _flag(key, "Active") or _flag(key, "Enabled") != row["enabled"]
            or _value(key, "TcpPort") != row["tcp_port"]
            or _value(key, "TcpDynamicPorts") != row["dynamic_ports"]):
        raise Refusal("TCP binding changed on the selected registry key")


def _order(operation):
    # Install replacement ports before clearing old ones; enable before disabling.
    _, field, value = operation
    if field == "enabled":
        return 2 if value else 3
    return 0 if value else 1


def apply_bindings(current, plan, result):
    """Check every handle first; a failed write or readback must never be replayed."""
    import winreg

    ident = current["instance_id"]
    path = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{ident}\MSSQLServer\SuperSocketNetLib\Tcp"
    access = winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY
    groups = current["protocols"]["tcp"]["bindings"]
    operations = []
    with ExitStack() as stack:
        keys = {}
        for label, change in plan["changes"].items():
            _, _, name, field = label.split(".")
            operations.append((name, field, change["new"]))
            if name not in keys:
                handle = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path + "\\" + name, 0, access)
                keys[name] = stack.enter_context(handle)
                _check_handle(keys[name], groups[name])
        verified = {}
        for name, field, value in sorted(operations, key=_order):
            result.pop("confirmed", None)
            if inventory(current["instance_name"], standalone=True) != current:
                raise Refusal("Local instance or network configuration changed before write")
            key = keys[name]
            _check_handle(key, groups[name])
            kind = winreg.REG_DWORD if field == "enabled" else winreg.REG_SZ
            result.update(attempted=True, confirmed=verified.copy())
            winreg.SetValueEx(key, _VALUES[field], 0, kind, int(value) if field == "enabled" else value)
            groups[name][field] = value
            _check_handle(key, groups[name])
            label = f"tcp.bindings.{name}.{field}"
            verified[label] = plan["changes"][label]
        result.pop("confirmed", None)
        if inventory(current["instance_name"], standalone=True) != current:
            raise Refusal("Local instance or network configuration changed during readback")


_PROTOCOL_VALUES = {
    "tcp.keep_alive_ms": ("Tcp", "KeepAlive"),
    "named_pipes.pipe_name": ("Np", "PipeName"),
}


def protocol_inventory(instance_name):
    """Require a typed registration and values that can be used for rollback."""
    current = inventory(instance_name, standalone=True)
    instance = current["instance_name"]
    with _open(_discovery._REGISTRY_PATH) as key:
        if not instance.isascii() or _value(key, instance) != current["instance_id"]:
            raise Refusal("Local instance registration does not match inventory")
    tcp = current["protocols"]["tcp"]
    _keep_alive(tcp["keep_alive_ms"])
    return current


def protocol_plan(current, settings, instance_id):
    """Restrict the advisory diff to the two existing protocol properties."""
    if not isinstance(instance_id, str) or current["instance_id"] != instance_id:
        raise Refusal("Pin the registered instance_id from network inventory")
    _fields(settings, {"keep_alive_ms", "pipe_name"})
    changes = diff(current["protocols"], settings)
    instance = current["instance_name"]
    previous = {label.split(".")[1]: change["old"] for label, change in changes.items()}
    rollback = {"instance_name": instance, "instance_id": instance_id, "settings": previous}
    service = "MSSQLSERVER" if instance.upper() == "MSSQLSERVER" else "MSSQL$" + instance
    return {"instance_name": instance, "instance_id": instance_id, "service_name": service,
            "changes": changes, "rollback": rollback if changes else {},
            "restart_required_if_applied": bool(changes)}


def apply_protocol_settings(current, plan, result):
    """Open all existing targets before writing; never replay an uncertain write."""
    import winreg

    ident = current["instance_id"]
    root = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{ident}\MSSQLServer\SuperSocketNetLib"
    access = winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY
    with ExitStack() as stack:
        targets = {}
        for label, change in plan["changes"].items():
            protocol, field = _PROTOCOL_VALUES[label]
            handle = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root + "\\" + protocol, 0, access)
            key = stack.enter_context(handle)
            number = field == "KeepAlive"
            if _value(key, field, number=number) != change["old"]:
                raise Refusal("Protocol setting changed during registry preflight")
            targets[label] = (key, field, number)

        verified = {}
        for label, (key, field, number) in targets.items():
            change = plan["changes"][label]
            result.pop("confirmed", None)
            if (protocol_inventory(current["instance_name"]) != current
                    or _value(key, field, number=number) != change["old"]):
                raise Refusal("Local instance or protocol configuration changed before write")
            kind = winreg.REG_DWORD if number else winreg.REG_SZ
            result.update(attempted=True, confirmed=verified.copy())
            winreg.SetValueEx(key, field, 0, kind, change["new"])
            if _value(key, field, number=number) != change["new"]:
                raise Refusal("Protocol setting readback failed")
            group, setting = label.split(".")
            current["protocols"][group][setting] = change["new"]
            verified[label] = change
        result.pop("confirmed", None)
        if protocol_inventory(current["instance_name"]) != current:
            raise Refusal("Local instance or protocol configuration changed during readback")


def projection(current):
    """Only expose settings whose setter planner proves an empty diff."""
    protocols = current["protocols"]
    tcp = protocols["tcp"]
    settings, omitted = {}, {}
    try:
        settings.update(keep_alive_ms=_keep_alive(tcp["keep_alive_ms"]),
                        pipe_name=_pipe(protocols["named_pipes"]["pipe_name"]))
    except Refusal as exc:
        omitted["protocol_settings"] = str(exc)
    bindings = {}
    for key, row in tcp["bindings"].items():
        if key == "IPAll":
            continue
        if not row["active"] or bool(row["tcp_port"]) == bool(row["dynamic_ports"]):
            omitted[key] = "Inactive address or no unique port mode"
            continue
        options = {"ip_address": row["ip_address"], "enabled": row["enabled"]}
        if row["tcp_port"]:
            options["tcp_port"] = row["tcp_port"]
        else:
            options["use_dynamic_port"] = True
        bindings[key] = options
    try:
        if not binding_plan(current, bindings, current["instance_id"])["changes"]:
            settings["bindings"] = bindings
    except Refusal as exc:
        omitted["bindings"] = str(exc)
    return {"settings": settings, "omitted": omitted}


def applicable(current, settings):
    """Whether one setter supports this shape, not proof of write access."""
    try:
        if settings.keys() == {"bindings"}:
            binding_plan(current, settings["bindings"], current["instance_id"])
        else:
            protocol_plan(current, settings, current["instance_id"])
        return True
    except Refusal:
        return False


def delta(changes):
    """Group the registry planner's leaf operations by protocol and IP group."""
    result = {}
    for path, pair in changes.items():
        *parents, field = path.split(".")
        node = result
        for key in parents:
            node = node.setdefault(key, {})
        node[field] = pair
    return result


def managed(name, opts, functions, key, *, confirm, **kwargs):
    """Dispatch once, preserving activation and recovery facts outside Salt changes."""
    test = opts.get("test", False)
    invalid = _operation.state(name, None, test)
    if type(test) is not bool:
        return invalid
    try:
        reply = functions[key](test=test, confirm=confirm, **kwargs)
        ret = _operation.state(name, reply, test)
        if ret != invalid:
            for field in ("status", "error", "service_name", "restart_required",
                          "restart_required_if_applied", "rollback", "planned_changes"):
                if field in reply:
                    ret[field] = reply[field]
        return ret
    except Exception:
        return invalid
