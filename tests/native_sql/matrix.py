"""Check local native SQL reports against an explicit multi-environment plan."""

import importlib.util
import json
import re
from pathlib import Path

# Under -P load only the reviewed sibling, never a module from the working directory.
_spec = importlib.util.spec_from_file_location(
    "summarize", Path(__file__).with_name("summarize.py")
)
schema = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(schema)


def valid_lanes(names):
    return (
        isinstance(names, list)
        and all(name in schema.LANES for name in names)
        and len(set(names)) == len(names)
    )


def profiles(plan):
    targets = plan.get("targets")
    if set(plan) != {"targets"} or not isinstance(targets, list) or not targets:
        raise ValueError
    seen = []
    for target in targets:
        if not isinstance(target, dict):
            raise ValueError
        required = target.get("require")
        unsupported = target.get("unsupported", [])
        if not required or not valid_lanes(required) or not valid_lanes(unsupported):
            raise ValueError
        if not set(unsupported) <= set(required):
            raise ValueError
        absent = "driver-missing" in required
        if absent and len(required) != 1:
            raise ValueError
        keys = set(schema.ENVIRONMENT)
        if not absent:
            keys.add("driver_file_version")
        profile = {k: v for k, v in target.items() if k not in ("require", "unsupported")}
        if set(profile) != keys or profile in seen:
            raise ValueError
        # Reuse the producer's environment rules, not its lane-specific outcomes.
        lane = "driver-missing" if absent else "windows"
        if not schema.valid_evidence(dict(profile, lane=lane, stage="complete")):
            raise ValueError
        seen.append(profile)
    return seen


def check_target(target, profile, pin, paths):
    lanes = dict.fromkeys(target["require"], "missing")
    lanes.update(dict.fromkeys(target.get("unsupported", []), "unsupported"))
    issues = []
    for path in paths:
        row = schema.read_report(path)
        item = schema.result(row)
        lane = item["lane"]
        if lane not in lanes or lanes[lane] == "unsupported":
            issues.append("invalid-report" if lane is None else "unexpected-report")
        elif lanes[lane] != "missing":
            lanes[lane] = "duplicate"
        elif item["status"] == "passed" and (
            row.get("sha256") != pin or any(row.get(k) != v for k, v in profile.items())
        ):
            lanes[lane] = "invalid"
        else:
            lanes[lane] = item["status"]
    return {"profile": profile, "lanes": lanes, "issues": issues}


def aggregate(plan, pin, reports, require_all_years):
    expected = profiles(plan)
    grouped = {str(i): [] for i in range(len(expected))}
    for number, path in reports:
        if number not in grouped:
            raise ValueError
        grouped[number].append(Path(path))
    results = []
    years = set()
    for index, profile in enumerate(expected):
        result = check_target(plan["targets"][index], profile, pin, grouped[str(index)])
        if result["lanes"].get("windows") == "passed":
            years.add(profile["year"])
        results.append(result)
    missing_years = sorted(set(schema.YEARS.values()) - years)
    return {
        "missing_windows_years": missing_years,
        "complete": not (require_all_years and missing_years)
        and all(not r["issues"] and set(r["lanes"].values()) == {"passed"} for r in results),
        "targets": results,
        "windows_years": sorted(years),
    }


def main(argv=None):
    parser = schema.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--sha256", required=True, action="append")
    parser.add_argument("--plan", required=True, action="append")
    parser.add_argument(
        "--require-all-years", action="store_true", help="require Windows Auth on all SQL years"
    )
    parser.add_argument("--report", nargs=2, action="append", default=[], metavar=("INDEX", "FILE"))
    args = parser.parse_args(argv)
    if len(args.sha256) != 1 or len(args.plan) != 1:
        parser.error("ambiguous plan or pin")
    paths = args.plan + [path for _, path in args.report]
    if any(path.replace("\\", "/").startswith("//") for path in paths):
        parser.error("nonlocal input")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", args.sha256[0]):
        parser.error("invalid pin")
    try:
        summary = aggregate(
            schema.read_report(Path(args.plan[0])),
            args.sha256[0].lower(),
            args.report,
            args.require_all_years,
        )
    except ValueError:
        parser.error("invalid plan")
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
