"""Caller-owned sample metadata, analysis profile, and indexed CRAM consumer."""

import json
import os
import tomllib
from pathlib import Path

from gwflow import Task, Workflow, task_template
from gwflow_dna_read_alignment import (
    Adapters,
    DnaMappingParameters,
    FastqPair,
    ReadGroup,
    ReferenceBundle,
    align_reads,
)


@task_template
def count_mapped(cram, crai, reference, image):
    task = Task(inputs=[cram, crai, reference.fasta, reference.fai])
    count = task.target(
        "count", inputs=task.inputs, outputs=["mapped.txt"], image=image,
        stage_as={
            "sample.cram": cram, "sample.cram.crai": crai,
            "ref.fa": reference.fasta, "ref.fa.fai": reference.fai,
        },
    )
    # A regional query requires the retained index as well as the CRAM.
    count << "samtools view -c -T ref.fa sample.cram chrSynthetic:1-4096 > mapped.txt"
    task.retain("count", source=count.output("mapped.txt"), path="mapped.txt")
    return task


limits = {"cores": 1, "memory": "2g", "walltime": "00:10:00"}
gwf = Workflow(defaults=limits)
here = Path(__file__).parent
local_image = os.environ["FIXTURE_SIF"]
profile = tomllib.loads((here / "mapping-profile.toml").read_text())["mapping"]
reference = ReferenceBundle(
    fasta="data/reference.fa", fai="data/reference.fa.fai",
    bwa_indexes=tuple("data/reference.fa" + suffix for suffix in
                      (".0123", ".amb", ".ann", ".bwt.2bit.64", ".pac")),
)

for key, sample in json.loads((here / "samples.json").read_text()).items():
    pairs = [
        FastqPair(
            r1=pair["r1"], r2=pair["r2"], read_group=ReadGroup(**pair["read_group"]),
            adapters=Adapters(**pair.get("adapters", {})),
        )
        for pair in sample["pairs"]
    ]
    defaults = profile if sample.get("use_profile", True) else {}
    parameters = DnaMappingParameters(**(defaults | sample.get("overrides", {})))
    mapping = gwf.task(
        align_reads(sample_name=sample["sample_name"], fastq_pairs=pairs,
                reference=reference, parameters=parameters, image=os.environ.get("ALIGNMENT_SIF"),
                resources={"default": limits}),
        alias="map", key=key, result_dir=f"mapping/{key}",
    )
    gwf.task(
        count_mapped(mapping.outputs["cram"], mapping.outputs["crai"], reference, local_image),
        alias="count", key=key, result_dir=f"counts/{key}",
    )
