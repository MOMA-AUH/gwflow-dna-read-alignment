"""Map one sample in a gwflow Task using caller-supplied files and resources."""

import os
import tomllib
from pathlib import Path

from gwflow import Workflow
from gwflow_dna_read_alignment import (
    Adapters,
    DnaMappingParameters,
    FastqPair,
    ReadGroup,
    ReferenceBundle,
    align_reads,
)


here = Path(__file__).resolve().parent
config = tomllib.loads((here / "inputs.toml").read_text())
profile = tomllib.loads((here / "mapping-profile.toml").read_text())["mapping"]
sample = config["sample"]

reference = ReferenceBundle(**config["reference"])
pairs = [
    FastqPair(
        r1=pair["r1"],
        r2=pair["r2"],
        read_group=ReadGroup(**pair["read_group"]),
        adapters=Adapters(**pair.get("adapters", {})),
    )
    for pair in config["pairs"]
]

gwf = Workflow(
    preparation_defaults=config["preparation"],
    completion_defaults=config["completion"],
)
gwf.task(
    align_reads(
        sample_name=sample["name"],
        fastq_pairs=pairs,
        reference=reference,
        parameters=DnaMappingParameters(**(profile | config.get("mapping_overrides", {}))),
        image=os.environ.get("ALIGNMENT_SIF"),
        resources=config["resources"],
    ),
    alias="map",
    key=sample["key"],
    result_dir=f"mapping/{sample['key']}",
)
