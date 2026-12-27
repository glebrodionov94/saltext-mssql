"""Local standalone report package evidence. This module cannot run setup."""

from saltext.mssql.utils import _rs_ops_provider as _local
from saltext.mssql.utils import _rs_package as _package
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_package"


def __virtual__():
    if not is_windows():
        return False, "Report package inventory requires a local Windows Minion"
    return __virtualname__


def edition_name(name, edition_id):
    """
    Look up a report edition without inspecting the local installation.

    Use SSRS or PBIRS and an integer (Int32 or UInt32). Return the product,
    unsigned edition_id, edition, edition_name and known flag. Unmapped IDs
    yield Unknown for both labels and known=False. Invalid input or a known
    ID for the other product returns result=False. No licensing rights are
    established by this lookup.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.edition_name name=SSRS edition_id=2176971986
    """
    if type(edition_id) is not int or not -(1 << 31) <= edition_id <= 0xFFFFFFFF:
        return {"result": False, "error": "edition_id must be a signed or unsigned 32-bit integer"}
    # Only the offline converter accepts signed representations; WMI stays UInt32.
    if edition_id < 0:
        edition_id += 1 << 32
    try:
        name = _local.product(name)
        edition, label = _package.edition_labels(name, edition_id)
    except ValueError:
        return {"result": False, "error": "Unsupported SSRS/PBIRS product or edition pairing"}
    return {
        "result": True,
        "name": name,
        "edition_id": edition_id,
        "edition": edition,
        "edition_name": label,
        "known": edition != "Unknown",
    }


def inventory(name="SSRS", media_path=None):
    """
    Return local standalone SSRS or PBIRS installation and edition evidence.

    Optionally inspect a staged installer on a fixed local drive. Version
    resources do not authenticate the file or establish licensing rights.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.inventory name=PBIRS
    """
    try:
        data = _local.registration(name)
    except Exception:
        return {"result": False, "error": "Check local SSRS/PBIRS registration and read rights"}
    data["edition"] = None
    if data["installed"]:
        try:
            data.update(_package.edition(data["name"], data["version"]))
        except Exception:
            return {"result": False, **data, "error": "Check local report WMI edition access"}
    if media_path is not None:
        try:
            data["media"] = _package.media(data["name"], media_path)
        except Exception:
            return {"result": False, **data, "error": "Check local report installer and product"}
    return {"result": True, **data}


def plan(name, action, expected_version, expected_edition_id, media_path=None):
    """
    Return a review-only checklist for upgrade, repair or uninstall, never commands.

    Pin the exact installed version and known edition ID from inventory. Upgrade
    and repair require local media. Uninstall rejects media. Success means the
    checklist was produced, not that licensing, safety or setup was verified.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.plan name=PBIRS action=uninstall expected_version=15.0.1.4 expected_edition_id=2017617798
    """
    result = {"result": False, "changes": {}, "review_only": True}
    if (
        action not in ("upgrade", "repair", "uninstall")
        or (action == "uninstall") != (media_path is None)
        or type(expected_edition_id) is not int
        or not isinstance(expected_version, str)
    ):
        return dict(result, error="Check action, media requirements and inventory pins")
    current = inventory(name)
    if not current["result"]:
        return dict(result, error=current["error"])
    if (
        not current["installed"]
        or current["status"] not in ("running", "stopped")
        or current["edition"] == "Unknown"
        or current["version"] != expected_version
        or current["edition_id"] != expected_edition_id
    ):
        return dict(result, error="Check stable service and matching known edition and version")
    checks = ["verify_catalog_and_key_backups", "review_dependencies", "approve_maintenance_window"]
    if action == "uninstall":
        checks.append("approve_removal")
    else:
        try:
            candidate = _package.media(current["name"], media_path)
        except Exception:
            return dict(result, error="Check local report installer and product")
        source = tuple(map(int, current["version"].split(".")))
        source += (0,) * (4 - len(source))
        target = tuple(map(int, candidate["product_version"].split(".")))
        if (action == "upgrade" and target <= source) or (action == "repair" and target != source):
            return dict(result, error="Use newer media for upgrade or matching media for repair")
        result["candidate"] = candidate
        checks.extend(["verify_signature_and_digest", "verify_entitlement"])
        checks.append("verify_repair_need" if action == "repair" else "verify_upgrade_path")
    return dict(result, result=True, action=action, current=current, required_checks=checks)
