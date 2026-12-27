"""Read-only SQL Server registry adapter and network policy checks."""

import re
from ipaddress import ip_address

from saltext.mssql.utils import _discovery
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


def _bindings(path, tcp):
    import winreg

    groups = {}
    for i in range(winreg.QueryInfoKey(tcp)[0]):
        name = winreg.EnumKey(tcp, i)
        if not re.fullmatch(r"IP(All|[1-9][0-9]*)", name):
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
    pattern = r"[A-Za-z0-9_$-]{1,16}"
    if not isinstance(instance_name, str) or not re.fullmatch(pattern, instance_name):
        raise Refusal("Specify one local SQL Server instance name")
    matches = [item for item in _discovery.discover_instances()
               if item["name"].casefold() == instance_name.casefold()]
    if len(matches) != 1:
        raise Refusal("Expected exactly one matching local SQL Server instance")
    item = matches[0]
    ident = item["instance_id"]
    if not re.fullmatch(r"MSSQL[0-9]+\.[A-Za-z0-9_$-]+", ident, re.ASCII | re.I):
        raise Refusal("Invalid SQL Server registry instance ID")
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
               "bindings": _bindings(network + r"\Tcp", key)}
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


def _binding(row, options, listen_all):
    fields = {"tcp_port", "use_dynamic_port"}
    if not listen_all:
        fields.update(("enabled", "ip_address"))
    _fields(options, fields)
    changes = {}
    if not listen_all:
        address = options.get("ip_address")
        try:
            matches = isinstance(address, str) and str(ip_address(address)) == row["ip_address"]
        except ValueError:
            matches = False
        if not matches or len(options) == 1:
            raise Refusal("Pin the current ip_address and specify enabled or a port mode")
        if not row["active"]:
            raise Refusal("Cannot target an inactive address")
        if "enabled" in options:
            if type(options["enabled"]) is not bool:
                raise Refusal("enabled must be a boolean")
            changes["enabled"] = options["enabled"]
    if "use_dynamic_port" in options:
        if options["use_dynamic_port"] is not True or "tcp_port" in options:
            raise Refusal("Use either use_dynamic_port: true or tcp_port")
        # Preserve the assigned number: a positive dynamic port is not a static port.
        changes.update(tcp_port="", dynamic_ports=row["dynamic_ports"] or "0")
    elif "tcp_port" in options:
        port = options["tcp_port"]
        changes.update(tcp_port=_ports(str(port) if type(port) is int else port), dynamic_ports="")
    return changes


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


def diff(protocols, settings):
    _fields(settings, {"keep_alive_ms", "pipe_name", "listen_on_all_ips", "bindings"})
    tcp = protocols["tcp"]
    changes = {}
    if settings.keys() & {"bindings", "listen_on_all_ips"}:
        changes = _binding_diff(tcp, settings)
    if "keep_alive_ms" in settings:
        value = settings["keep_alive_ms"]
        if type(value) is not int or not 0 <= value <= 2147483647:
            raise Refusal("keep_alive_ms must be an integer in 0..2147483647")
        if value != tcp["keep_alive_ms"]:
            changes["tcp.keep_alive_ms"] = {"old": tcp["keep_alive_ms"], "new": value}
    if "pipe_name" in settings:
        old = protocols["named_pipes"]["pipe_name"]
        new = _pipe(settings["pipe_name"])
        if old.casefold() != new.casefold():
            changes["named_pipes.pipe_name"] = {"old": old, "new": new}
    return changes
