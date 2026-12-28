"""Local standalone report package evidence. This module cannot run setup."""

import re

from saltext.mssql.utils import _reporting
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

    Read edition and version from item.state; exists=False means no installation.
    Optionally inspect a staged installer on a fixed local drive. Version
    resources do not authenticate the file or establish licensing rights.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.inventory name=PBIRS
    """
    current = _installed(name)
    if not current["result"]:
        return current
    data = {k: v for k, v in current.items() if k != "result"}
    if data["installed"]:
        result = _reporting.item(data["name"], data, {})
    else:
        result = dict(result=True, exists=False, item=None, metadata=data)
    if media_path is not None:
        try:
            result["media"] = _package.media(data["name"], media_path)
        except Exception:
            return dict(result, result=False, error="Check local report installer and product")
    return result


def _installed(name):
    try:
        data = _local.registration(name)
    except Exception:
        return {"result": False, "error": "Check local SSRS/PBIRS registration and read rights"}
    data["edition"] = None
    if data["installed"]:
        try:
            data.update(_package.edition(data["name"], data["version"]))
        except Exception:
            return {"result": False, "metadata": data, "error": "Check local report WMI edition access"}
    return {"result": True, **data}


def plan(name, action, expected_version, expected_edition_id, media_path=None):
    """
    Return a review-only checklist for upgrade, repair or uninstall, never commands.

    This checklist does not authenticate media; use preflight for that.
    Pin the exact installed version and known edition ID from inventory. Upgrade
    and repair require local media. Uninstall rejects media. Success means the
    checklist was produced, not that licensing, safety or setup was verified.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.plan name=PBIRS action=uninstall expected_version=15.0.1.4 expected_edition_id=2017617798
    """
    return _review(name, action, expected_version, expected_edition_id, media_path)


def preflight(
    name, action, expected_version, expected_edition_id, media_path,
    expected_media_version, expected_sha256,
):
    """
    Check local upgrade or repair media offline without executing setup.

    Pin the installed product, unsigned edition ID and version, and supply
    the exact four-part media product version and independently approved
    SHA-256. Require cached Windows trust for a Microsoft signature. Return
    review_only, empty changes, and either current and candidate evidence
    or a sanitized error. This does not verify entitlement or approve setup.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_package.preflight name=PBIRS action=upgrade expected_version=15.0.1.4 expected_edition_id=2017617798 media_path='D:\\Media\\PowerBIReportServer.exe' expected_media_version=15.0.2.3 expected_sha256=$APPROVED_SHA256
    """
    return _review(
        name, action, expected_version, expected_edition_id, media_path,
        pins=(expected_media_version, expected_sha256),
    )


def _matching_pins(name, action, current, version, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        return False
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{2}(?:\.[0-9]{1,5}){3}", version):
        return False
    try:
        product = _local.product(name)
        edition, _ = _package.edition_labels(product, current["edition_id"])
    except ValueError:
        return False
    source = tuple(map(int, current["version"].split(".")))
    target = tuple(map(int, version.split(".")))
    return (
        current["name"] == product and current["edition"] == edition
        and len(source) == 4 and max(source + target) <= 65535
        and target[0] == source[0] and source[0] in (14, 15, 16)
        and current["version"] == ".".join(map(str, source))
        and version == ".".join(map(str, target))
        and ((action == "repair" and target == source) or (action == "upgrade" and target > source))
    )


def _review(name, action, expected_version, expected_edition_id, media_path, pins=None):
    result = {"result": False, "changes": {}, "review_only": True, "kind": "checklist"}
    if (
        action not in ("upgrade", "repair", "uninstall")
        or (action == "uninstall") != (media_path is None)
        or type(expected_edition_id) is not int
        or not isinstance(expected_version, str)
    ):
        return dict(result, error="Check action, media requirements and inventory pins")
    current = _installed(name)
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
    if pins is not None and not _matching_pins(name, action, current, *pins):
        return dict(result, error="Unsupported product, edition, version path or SHA-256 pin")
    checks = ["verify_catalog_and_key_backups", "review_dependencies", "approve_maintenance_window"]
    if action == "uninstall":
        checks.append("approve_removal")
    else:
        try:
            if pins is None:
                candidate = _package.media(current["name"], media_path)
            else:
                candidate = _package.verified_media(current["name"], media_path, pins[1])
                if candidate["product_version"] != pins[0]:
                    return dict(result, error="Report media product version does not match pin")
        except Exception:
            if pins is None:
                return dict(result, error="Check local report installer and product")
            return dict(result, error="Check media, product, digest and cached signature trust")
        source = tuple(map(int, current["version"].split(".")))
        source += (0,) * (4 - len(source))
        target = tuple(map(int, candidate["product_version"].split(".")))
        if (action == "upgrade" and target <= source) or (action == "repair" and target != source):
            return dict(result, error="Use newer media for upgrade or matching media for repair")
        result["candidate"] = candidate
        checks.append("verify_signature_and_digest" if pins is None else "review_revocation_freshness")
        checks.append("verify_entitlement")
        checks.append("verify_repair_need" if action == "repair" else "verify_upgrade_path")
    return dict(result, result=True, action=action, current=current, required_checks=checks)
