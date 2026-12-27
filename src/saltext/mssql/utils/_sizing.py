"""Pure, deterministic SQL Server sizing policy. No I/O or apply path."""

from dataclasses import asdict, dataclass

_OPTIONS = {
    "maxdop": "max degree of parallelism",
    "min_memory_mb": "min server memory (MB)",
    "max_memory_mb": "max server memory (MB)",
}


class Refusal(ValueError):
    """Safe diagnostic without caller or provider text."""


def _integer(label, value, low=0, high=2147483647):
    if type(value) is not int or not low <= value <= high:
        raise Refusal(f"{label} must be an integer in the supported range")
    return value


@dataclass(frozen=True, kw_only=True)
class Policy:
    """Omitted MAXDOP and maximum are dynamic. An omitted minimum is retained."""

    maxdop: int | None = None
    min_memory_mb: int | None = None
    max_memory_mb: int | None = None
    min_memory_percent: int | None = None
    max_memory_percent: int | None = None

    def __post_init__(self):
        if self.maxdop is not None:
            _integer("maxdop", self.maxdop)
        for key in ("min_memory", "max_memory"):
            mb = getattr(self, key + "_mb")
            percent = getattr(self, key + "_percent")
            low = 1 if key == "max_memory" else 0
            if mb is not None and percent is not None:
                raise Refusal(f"Choose MB or percent for {key}, not both")
            if mb is not None:
                _integer(key + "_mb", mb, low)
            if percent is not None:
                _integer(key + "_percent", percent, low, 99)


def _memory(total, mb, percent, default):
    if percent is not None:
        return total * percent // 100
    return mb if mb is not None else default


def _dynamic_maxdop(nodes):
    width = min(node["schedulers"] for node in nodes)
    if len(nodes) == 1:
        return min(8, width)
    return width if width <= 16 else min(16, width // 2)


def _evidence(host, nodes):
    major = _integer("SQL Server major version", host.get("major_version"), 14, 17)
    edition = host.get("edition")
    editions = (
        "Standard Edition",
        "Enterprise Edition",
        "Enterprise Edition: Core-based Licensing",
        "Developer Edition",
        "Enterprise Evaluation Edition",
        "Evaluation Edition",
        "Standard Developer Edition",
        "Enterprise Developer Edition",
    )
    if not isinstance(edition, str) or edition.removesuffix(" (64-bit)") not in editions:
        raise Refusal("Unsupported or unknown SQL Server edition")
    if _integer("is_clustered", host.get("is_clustered"), 0, 1):
        raise Refusal("Clustered instances are not supported")
    topology = [
        {
            "node_id": _integer("node_id", row.get("node_id")),
            "schedulers": _integer("schedulers", row.get("schedulers"), 1),
        }
        for row in nodes
    ]
    if not topology or len({row["node_id"] for row in topology}) != len(topology):
        raise Refusal("Missing or duplicate online scheduler nodes")
    return {
        "major_version": major,
        "edition": edition,
        "is_clustered": 0,
        "physical_memory_mb": _integer("physical_memory_mb", host.get("physical_memory_mb"), 1),
        "nodes": sorted(topology, key=lambda node: node["node_id"]),
    }


def _current(options):
    by_name = {row.get("name"): row for row in options}
    if len(options) != len(_OPTIONS) or set(by_name) != set(_OPTIONS.values()):
        raise Refusal("Missing or ambiguous configuration options")
    current = {}
    for key, name in _OPTIONS.items():
        row = by_name[name]
        low = _integer("minimum", row.get("minimum"))
        high = _integer("maximum", row.get("maximum"), low)
        current[key] = {
            "name": name,
            "value": _integer("value", row.get("value"), low, high),
            "value_in_use": _integer("value_in_use", row.get("value_in_use"), low, high),
            "minimum": low,
            "maximum": high,
        }
    return current


def plan(host, nodes, options, policy=Policy()):
    """Return a preview relative to configured (not normalized running) values."""
    evidence = _evidence(host, nodes)
    nodes = evidence["nodes"]
    current = _current(options)
    total = evidence["physical_memory_mb"]
    # Conservative policy limit, not a claim about total process memory.
    ceiling = 128 * 1024 if evidence["edition"].startswith("Standard ") else total
    recommended = {
        "maxdop": _dynamic_maxdop(nodes) if policy.maxdop is None else policy.maxdop,
        "min_memory_mb": _memory(
            total,
            policy.min_memory_mb,
            policy.min_memory_percent,
            current["min_memory_mb"]["value"],
        ),
        "max_memory_mb": _memory(
            total,
            policy.max_memory_mb,
            policy.max_memory_percent,
            min(ceiling, total * 75 // 100),
        ),
    }
    if recommended["maxdop"] > sum(node["schedulers"] for node in nodes):
        raise Refusal("MAXDOP exceeds visible online schedulers")
    if not recommended["min_memory_mb"] <= recommended["max_memory_mb"] < total:
        raise Refusal("Require minimum <= maximum < physical memory")
    if recommended["max_memory_mb"] > ceiling:
        raise Refusal("Maximum exceeds the sizing policy ceiling for this edition")
    for key, value in recommended.items():
        _integer(key, value, current[key]["minimum"], current[key]["maximum"])
    return {
        "inputs": asdict(policy),
        "evidence": evidence,
        "current": current,
        "recommended": recommended,
        "changes": {
            key: {"old": current[key]["value"], "new": value}
            for key, value in recommended.items()
            if value != current[key]["value"]
        },
    }
