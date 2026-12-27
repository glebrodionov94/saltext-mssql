"""Conservative public Database Mail grant reconciliation."""


def validate(ensure, public, default, error):
    if public is None and default is None:
        return
    if (ensure != "present" or type(public) is not bool
            or (default is not None and type(default) is not bool)
            or (default and not public)):
        raise error("Use boolean profile switches; default_profile=True requires public_profile=True")


def grants(rows, profiles, bit, error):
    result = {}
    ids = {row["profile_id"] for row in profiles}
    for row in rows:
        profile = row["profile_id"]
        principal = row.get("principal_id")
        name = row.get("principal_name")
        if (profile not in ids or type(principal) is not int or principal < 0
                or not isinstance(name, str) or not name
                or (principal == 0) != (name == "public") or (profile, principal) in result):
            raise error("Ambiguous Database Mail principal grants")
        result[profile, principal] = bit(row.get("is_default"))
    return result


def reconcile(current, public, default, error):
    """Return the desired public default bit, or None for no access change."""
    if public is None:
        return None
    if not public:
        if current["granted"]:
            raise error("Refusing to revoke existing profile grants")
        return None
    profile = current["profile_id"]
    grants_by_id = current["grants"]
    if current["other_profiles"] or current["other_accounts"] or (
        (profile or current["account_id"]) and not current["linked"]
    ):
        raise error("Public access requires a dedicated pair")
    if any(pid == profile and principal != 0 for pid, principal in grants_by_id):
        raise error("Refusing to manage a profile with private grants")
    existing = grants_by_id.get((profile, 0))
    if default and any(pid != profile and principal == 0 and is_default
                       for (pid, principal), is_default in grants_by_id.items()):
        raise error("Refusing to replace another public default profile")
    if existing and default is False:
        raise error("Refusing to remove public default status")
    if existing is None or (not existing and default):
        return bool(default)
    return None
