"""Pure, deterministic SQL Server sizing policy. No I/O or apply path."""

from dataclasses import asdict, dataclass

_OPTIONS = {
    "maxdop": "max degree of parallelism",
    "min_memory_mb": "min server memory (MB)",
    "max_memory_mb": "max server memory (MB)",
}


class Refusal(ValueError):
    """Safe diagnostic without caller or provider text."""


class Unsupported(Refusal):
    """The identified SQL Server target falls outside the sizing policy."""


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


def _memory_source(mb, percent, default):
    if percent is not None:
        return "percent"
    return "explicit" if mb is not None else default


def _memory(total, mb, percent, default):
    if percent is not None:
        return total * percent // 100
    return mb if mb is not None else default


def _dynamic_maxdop(nodes):
    if len(nodes) == 1:
        return min(8, nodes[0]["schedulers"])
    # The per-node limit drops at 17; the narrowest node need not be limiting.
    widths = (node["schedulers"] for node in nodes)
    return min(width if width <= 16 else min(16, width // 2) for width in widths)


def check_target(host):
    """Reject unsupported targets before collecting more catalog data."""
    major = _integer("SQL Server major version", host.get("major_version"), 1)
    if not 14 <= major <= 17:
        raise Unsupported("Unsupported SQL Server major version")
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
    if not isinstance(edition, str) or not edition.strip():
        raise Refusal("Missing SQL Server edition")
    if edition.removesuffix(" (64-bit)") not in editions:
        raise Unsupported("Unsupported or unknown SQL Server edition")
    if _integer("is_clustered", host.get("is_clustered"), 0, 1):
        raise Unsupported("Clustered instances are not supported")
    return major, edition


def _evidence(host, nodes):
    major, edition = check_target(host)
    affinity = host.get("affinity_type_desc")
    if affinity not in ("AUTO", "MANUAL"):
        raise Refusal("Unknown CPU affinity mode")
    cpus = _integer("cpu_count", host.get("cpu_count"), 1)
    configured = _integer("scheduler_count", host.get("scheduler_count"), 1, cpus)
    node_count = _integer("online_node_count", host.get("online_node_count"), 1, configured)
    topology = [
        {
            "online_scheduler_count": _integer(
                "online_scheduler_count", row.get("online_scheduler_count"), 1
            ),
            "node_id": _integer("node_id", row.get("node_id")),
            "schedulers": _integer("schedulers", row.get("schedulers"), 1),
        }
        for row in nodes
    ]
    online = sum(row["schedulers"] for row in topology)
    if online > configured or any(
        row["schedulers"] != row["online_scheduler_count"] for row in topology
    ):
        raise Refusal("Inconsistent online scheduler inventory")
    if len(topology) != node_count or len({row["node_id"] for row in topology}) != len(topology):
        raise Refusal("Missing or duplicate online scheduler nodes")
    workers = _integer("max_workers_count", host.get("max_workers_count"), 1)
    stack = _integer("stack_size_in_bytes", host.get("stack_size_in_bytes"), 1)
    return {
        "max_workers_count": workers,
        "stack_size_in_bytes": stack,
        "worker_stack_reserve_mb": (workers * stack + 1048575) // 1048576,
        "cpu_count": cpus,
        "scheduler_count": configured,
        "online_schedulers": online,
        "online_node_count": node_count,
        "affinity_type_desc": affinity,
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
        unlimited = (key == "max_memory_mb" and row.get("value") == 0
                     and row.get("value_in_use") == 2147483647)
        current[key] = {
            "name": name,
            "value": _integer("value", row.get("value"), 0 if unlimited else low, high),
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
    remaining = total - evidence["worker_stack_reserve_mb"]
    # Conservative policy limit, not a claim about total process memory.
    ceiling = 128 * 1024 if evidence["edition"].startswith("Standard ") else total
    dop_limit = _dynamic_maxdop(nodes)
    memory_budget = min(ceiling, remaining * 75 // 100)
    recommended = {
        "maxdop": dop_limit if policy.maxdop is None else policy.maxdop,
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
            memory_budget,
        ),
    }
    if recommended["maxdop"] > evidence["online_schedulers"]:
        raise Refusal("MAXDOP exceeds visible online schedulers")
    if recommended["max_memory_mb"] < 128:
        raise Refusal("Maximum must be at least 128 MB after sizing")
    if not recommended["min_memory_mb"] <= recommended["max_memory_mb"] < total:
        raise Refusal("Require minimum <= maximum < physical memory")
    if recommended["max_memory_mb"] > ceiling:
        raise Refusal("Maximum exceeds the sizing policy ceiling for this edition")
    for key, value in recommended.items():
        _integer(key, value, current[key]["minimum"], current[key]["maximum"])
    warnings = []
    if not 1 <= recommended["maxdop"] <= dop_limit:
        warnings.append("Explicit MAXDOP is zero or exceeds the per-node guideline")
    if recommended["max_memory_mb"] > memory_budget:
        warnings.append("Explicit maximum exceeds the estimated single-instance memory budget")
    if recommended["min_memory_mb"] == recommended["max_memory_mb"]:
        if policy.max_memory_mb is None and policy.max_memory_percent is None:
            raise Refusal("Automatic maximum would equal the minimum")
        warnings.append("Equal minimum and maximum prevent dynamic memory adjustment")
    return {
        "warnings": warnings,
        "inputs": asdict(policy),
        "sources": {
            "maxdop": "automatic" if policy.maxdop is None else "explicit",
            "min_memory_mb": _memory_source(
                policy.min_memory_mb, policy.min_memory_percent, "configured"
            ),
            "max_memory_mb": _memory_source(
                policy.max_memory_mb, policy.max_memory_percent, "automatic"
            ),
        },
        "evidence": evidence,
        "current": current,
        "recommended": recommended,
        "changes": {
            key: {"old": current[key]["value"], "new": value}
            for key, value in recommended.items()
            if value != current[key]["value"]
        },
    }



def verified(snapshot, instance, policy=Policy(), *, maxdop=False):
    """Replay the exact request against one observation, not a second SQL read."""
    if (snapshot["result"] is not True or "reason" in snapshot or "error" in snapshot
            or snapshot["instance_name"].casefold() != instance.casefold()):
        raise Refusal("Invalid sizing response")
    evidence = snapshot["evidence"]
    expected = plan(evidence, evidence["nodes"], list(snapshot["current"].values()), policy)
    if maxdop and evidence["major_version"] < 15:
        raise Unsupported("Automatic MAXDOP requires SQL Server 2019 or later")
    if (any(snapshot[k] != v for k, v in expected.items())
            or any(type(v) is not int for v in snapshot["recommended"].values())):
        raise Refusal("Inconsistent sizing response")
    return expected
