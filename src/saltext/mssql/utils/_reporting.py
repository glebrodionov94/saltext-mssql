"""Report server configuration planning and local catalog checks."""

import ipaddress
import ntpath
import os
import re
from contextlib import closing
from urllib.parse import urlsplit

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _rs_ops_provider
from saltext.mssql.utils._sql import execute_query

_MEDIA = {"SSRS": "SQLServerReportingServices.exe", "PBIRS": "PowerBIReportServer.exe"}
_EDITIONS = {"developer": "Dev", "evaluation": "Eval"}


class Refusal(ValueError):
    """An operator-facing validation message, never raw provider input."""


def product(name):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in _MEDIA:
        raise Refusal("Select SSRS or PBIRS")
    return name.upper()


def media(name, path, digest, edition, accept):
    if accept is not True:
        raise Refusal("Installing reporting software requires accept_license=True")
    if not isinstance(edition, str) or edition.lower() not in _EDITIONS:
        raise Refusal("Select Developer or Evaluation explicitly")
    if (not isinstance(path, str) or not re.fullmatch(r'[A-Za-z]:\\[^:*?"<>|/\x00-\x1f]+', path)
            or ntpath.basename(path).lower() != _MEDIA[name].lower()
            or ntpath.normpath(path) != path):
        raise Refusal(f"Provide an existing local absolute path to {_MEDIA[name]}")
    if not isinstance(digest, str) or not re.fullmatch("[a-fA-F0-9]{64}", digest):
        raise Refusal("Provide the expected 64-character SHA-256 digest of the installer")
    try:
        _rs_ops_provider.fixed_path(path, _MEDIA[name])
        if not os.path.isfile(path):
            raise ValueError
    except Exception:
        raise Refusal("Use a regular installer on a fixed volume without redirection") from None
    return {"path": path, "digest": digest.lower(), "edition": _EDITIONS[edition.lower()]}


def _url(value):
    if not isinstance(value, str) or re.search(r"[\s\\?#@\x00-\x1f]", value):
        raise Refusal("Expected an HTTP(S) URL prefix with an explicit port")
    parsed = urlsplit(value)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host or not parsed.port or parsed.path not in ("", "/"):
        raise Refusal("Use a URL prefix such as https://reports.example.org:443")
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host)}]"
    elif host not in ("+", "*") and not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host):
        raise Refusal("Invalid reservation host")
    return f"{parsed.scheme}://{host}:{parsed.port}"


def plan(state, values, allow_wildcard):
    """Plan against a new native snapshot using previously validated values."""
    use_ssl = values.get("use_ssl")
    directories = []
    reservations = []
    secure = []
    names = []
    for app, prefix in (("web", "report_server"), ("portal", "reports")):
        directory = values.get(prefix + "_directory")
        urls = values.get(prefix + "_urls")
        old = state[prefix + "_directory"]
        existing = {_url(value) for value in state[prefix + "_urls"]}
        if directory is not None and old != directory:
            if existing:
                raise Refusal("Changing a reserved virtual directory requires a maintenance window")
            directories.append(("SetVirtualDirectory", app, directory))
        names.append((directory or old).casefold())
        if urls is not None:
            if not names[-1]:
                raise Refusal("Specify a directory and a nonempty URL list")
            wanted = set(urls)
            for value in sorted(wanted - existing):
                if urlsplit(value).hostname in ("+", "*") and allow_wildcard is not True:
                    raise Refusal("Wildcard URL reservations require allow_wildcard=True")
                reservations.append(("ReserveURL", app, value))
            existing |= wanted
        if use_ssl is True:
            ports = set(state[prefix + "_ports"])
            secure.append(any(url.startswith("https://") and urlsplit(url).port in ports
                              for url in existing))
    if names[0] and names[0] == names[1]:
        raise Refusal("The portal and web service need distinct virtual directories")
    steps = directories + reservations
    if use_ssl is True and not all(secure):
        raise Refusal("Configure matching HTTPS reservations and certificate bindings for both applications")
    if use_ssl is not None and use_ssl != state["use_ssl"]:
        steps.append(("SetSecureConnectionLevel", "server", use_ssl))
    return steps


def bound_to(state, server):
    current = state["database_server"].casefold().removesuffix("\\mssqlserver")
    return current == server.casefold() and state["logon_type"] == 2


def catalog_target(conn, instance, database):
    rows = execute_query(
        conn,
        """SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
                  CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
                  CAST(SERVERPROPERTY('IsClustered') AS int) AS clustered,
                  CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)) AS machine,
                  ISNULL(CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)),
                         N'MSSQLSERVER') AS instance_name,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin,
                  DB_ID(?) AS catalog_id, DB_ID(?) AS temp_id""",
        (database, database + "TempDB"),
    )["rows"]
    if len(rows) != 1 or rows[0]["is_admin"] != 1:
        raise Refusal("Fresh catalog creation requires a local SQL sysadmin")
    cap = rows[0]
    machine = os.environ.get("COMPUTERNAME", "")
    if (not machine or machine.casefold() != cap["machine"].casefold()
            or instance.casefold() != cap["instance_name"].casefold()
            or cap["clustered"] != 0 or cap["engine"] not in (2, 3) or (cap["major"] or 0) < 11):
        raise Refusal("Expected a matching local standalone SQL Server Standard or Enterprise engine")
    server = machine if instance.upper() == "MSSQLSERVER" else machine + "\\" + instance
    return server, (cap["catalog_id"] is not None, cap["temp_id"] is not None)


def batches(script):
    """Split only GO separators in scripts generated by the local reporting provider."""
    if not isinstance(script, str) or not script.strip():
        raise Refusal("Empty catalog script from the report server")
    return [s for s in re.split(r"(?im)^[ \t]*GO[ \t]*\x0d?$", script) if s.strip()]


def execute_batches(conn, scripts, completed):
    for stage, statements in scripts:
        for index, sql in enumerate(statements, 1):
            try:
                with closing(conn.cursor()) as cursor:
                    cursor.execute(sql)
                    while cursor.nextset():
                        pass
            except Exception:
                raise Refusal(f"Catalog {stage} batch {index} failed. Inspect both databases") from None
            completed[stage] = index


def apply_state(state_name, function, opts, *args, **kwargs):
    """Use Salt's test mode and retain only domain evidence on valid outcomes."""
    test = opts.get("test", False)
    if type(test) is not bool:
        return _operation.state(state_name, None, test)
    kwargs.setdefault("confirm", not test)
    try:
        reply = function(*args, test=test, **kwargs)
    except Exception:
        reply = _operation.outcome("failed", "Report server operation unavailable", stage="dispatch")
    result = _operation.state(state_name, reply, test)
    # The shared adapter forwards the delta by reference only for valid replies.
    if isinstance(reply, dict) and result["changes"] is reply.get("plan", reply.get("changes")):
        for key in ("activation", "restart_required", "acknowledged", "readback", "operations",
                    "requested_edition", "target"):
            if key in reply:
                result[key] = reply[key]
    return result


def item(name, state, settings, **metadata):
    """One local report product; its catalog server is not a connection selector."""
    observed = {k: v for k, v in state.items() if k not in ("name", "settings")}
    return dict(result=True, exists=True, item=dict(
        id={"name": name}, scope={}, state=observed, settings=settings, **metadata,
    ))


def web_arguments(values, allow_disable):
    keys = ("report_server_directory", "reports_directory", "report_server_urls", "reports_urls", "use_ssl")
    if not isinstance(values, dict) or not values or values.keys() - set(keys):
        raise Refusal("Provide a nonempty mapping of supported web settings")
    normalized = dict(values)
    for key, value in values.items():
        if key.endswith("_directory"):
            if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_$-]{0,127}", value):
                raise Refusal("Use a single simple virtual directory name")
        elif key.endswith("_urls"):
            if not isinstance(value, (list, tuple)) or not value:
                raise Refusal("Specify a nonempty URL list")
            try:
                normalized[key] = sorted({_url(url) for url in value})
            except ValueError:
                raise Refusal("Specify valid HTTP(S) prefixes with explicit ports") from None
        elif type(value) is not bool or (not value and not allow_disable):
            raise Refusal("Use a boolean use_ssl; disabling requires allow_disable=True")
    portal = values.get("reports_directory")
    if portal and portal.casefold() == values.get("report_server_directory", "").casefold():
        raise Refusal("The portal and web service need distinct virtual directories")
    return normalized


def web_delta(before, after):
    old, new = projection(before), projection(after)
    return {key: {"old": old[key], "new": new[key]} for key in (
        "report_server_directory", "reports_directory", "report_server_urls", "reports_urls", "use_ssl"
    ) if old[key] != new[key]}


def settings(state):
    """Only replayable web inputs; never infer opt-ins or collapse SSL levels."""
    result = {}
    for prefix in ("report_server", "reports"):
        directory = state[prefix + "_directory"]
        if directory and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_$-]{0,127}", directory):
            result[prefix + "_directory"] = directory
            if state[prefix + "_urls"]:
                result[prefix + "_urls"] = sorted({_url(v) for v in state[prefix + "_urls"]})
    return result


def expected(state, operation):
    result = dict(state)
    prefix = "report_server" if operation["application"] == "web" else "reports"
    value = operation["value"]
    if operation["method"] == "SetVirtualDirectory":
        result[prefix + "_directory"] = value
    elif operation["method"] == "ReserveURL":
        key = prefix + "_urls"
        result[key] = [*state[key], value]
    else:
        result["use_ssl"] = value
        result["secure_connection_level"] = int(value)
    return result


def projection(state):
    result = dict(state)
    for key in ("report_server_urls", "reports_urls"):
        result[key] = sorted(_url(url) for url in state[key])
    return result
