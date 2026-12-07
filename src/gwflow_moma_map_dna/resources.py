"""Resolve target budgets before generating commands or scheduler requests."""

import re
from decimal import Decimal


STAGES = {"map_pair", "mark_library_duplicates", "merge_libraries", "index_cram"}
# These small defaults also work for the synthetic fixture. Human references
# require explicit, site-tested budgets from the orchestrator.
DEFAULTS = {"cores": 1, "memory": "2g", "walltime": "01:00:00"}


def memory_mib(value):
    """Use explicit binary units so Slurm and gwflow local reserve the same memory."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgt])(?:i?b)?", str(value).strip(), re.I)
    if match is None:
        raise ValueError(f"memory must specify a size with units, for example '2g': {value!r}")
    quantity, unit = match.groups()
    bytes_per_unit = 1024 ** ("kmgt".index(unit.lower()) + 1)
    size = Decimal(quantity) * bytes_per_unit / (1024**2)
    if size < 1 or size != int(size):
        raise ValueError(f"memory must be a positive whole number of MiB: {value!r}")
    return int(size)


def target_options(overrides, stage, name):
    options = {
        **DEFAULTS,
        **overrides.get("default", {}),
        **overrides.get(stage, {}),
        **overrides.get(name, {}),
    }
    if type(options["cores"]) is not int or options["cores"] < 1:
        raise ValueError(f"cores for {name} must be a positive integer")
    size = memory_mib(options["memory"])
    if stage == "map_pair" and size < 8:
        raise ValueError("map_pair needs at least 8 MiB for a 1 MiB Samtools sort buffer")
    # Use integer MiB for both schedulers, even for requests in fractional GiB.
    options["memory"] = f"{size}m"
    return options


def validate_selectors(overrides, targets):
    for name in overrides:
        if name != "default" and name not in STAGES and name not in targets:
            raise ValueError(f"Unknown resource selector: {name!r}")
