"""One managed gwflow Task per sample, with a producer for each retained file."""

import hashlib
import json
import os
import shlex
from collections import defaultdict
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path
from urllib.parse import quote

from gwflow import Task, task_template

from .inputs import BWA_MEM2_SUFFIXES, FastqPair, ReferenceBundle, validate_sample
from .parameters import DnaMappingParameters
from .resources import memory_mib, target_options, validate_selectors


_REFERENCE = "ref/genome.fa"
_CRAM_FORMAT = "--output-fmt cram,version=3.0"


def _report_path(label: str, suffix: str) -> str:
    filename = quote(label, safe="") + suffix
    if len(filename) > 255:
        # A literal ! always becomes %21 in a directly encoded name.
        filename = "!" + hashlib.sha256(label.encode("ascii")).hexdigest() + suffix
    return "reports/" + filename


def _map_pair(
    task, number, pair, sample_name, reference_files, parameters, image, interleaver, resources
):
    name = f"map_pair_{number}"
    options = target_options(resources, "map_pair", name)
    # Interleaving, Cutadapt, fixmate and sort each use one thread. With fewer
    # than five cores the processes share CPUs and BWA receives a single thread.
    bwa_threads = max(1, options["cores"] - 4)
    sort_buffer = memory_mib(options["memory"]) // 8
    rg = pair.read_group
    read_group = r"\t".join(
        ("@RG", f"ID:{rg.ID}", f"SM:{sample_name}", f"LB:{rg.LB}", f"PL:{rg.PL}", f"PU:{rg.PU}")
    )
    cutadapt = [
        "cutadapt",
        "--cores",
        "1",
        "--interleaved",
        "--pair-filter=any",
    ]
    if parameters.minimum_read_length is not None:
        cutadapt.extend(["--minimum-length", str(parameters.minimum_read_length)])
    adapter_args = []
    if pair.adapters:
        for flag, sequence in (("-a", pair.adapters.r1), ("-A", pair.adapters.r2)):
            if sequence is not None:
                adapter_args.extend([flag, sequence])
    if adapter_args and parameters.minimum_adapter_overlap is not None:
        cutadapt.extend(["--overlap", str(parameters.minimum_adapter_overlap)])
    cutadapt.extend([*adapter_args, "-o", "-", "-"])
    trim = shlex.join(cutadapt)
    bwa = [
        "bwa-mem2",
        "mem",
        "-t",
        str(bwa_threads),
        "-p",
    ]
    if parameters.bwa_batch_size is not None:
        bwa.extend(["-K", str(parameters.bwa_batch_size)])
    if parameters.soft_clip_supplementary_alignments:
        bwa.append("-Y")
    bwa.extend(["-R", read_group, _REFERENCE, "-"])

    # xopen/dnaio detects the input compression from its magic bytes when reading.
    staged = {**reference_files, "reads/R1.fastq": pair.r1, "reads/R2.fastq": pair.r2}
    outputs = ["sorted.cram"]
    if adapter_args:
        outputs.append("trim.txt")
        trim += " 2>trim.txt"
    target = task.target(
        name, inputs=list(staged.values()), outputs=outputs, image=image, stage_as=staged, **options
    )
    # Embed the small validator so its source participates in gwflow command tracking
    # without tying reuse to the directory where the Python package was installed.
    target << (
        "set -euo pipefail\n"
        f"python -c {shlex.quote(interleaver)} reads/R1.fastq reads/R2.fastq |\n"
        f"  {trim} |\n"
        f"  {shlex.join(bwa)} |\n"
        "  samtools fixmate -@ 0 -m -u - - |\n"
        f"  samtools sort -@ 0 -m {sort_buffer}M --reference {_REFERENCE} {_CRAM_FORMAT} -o sorted.cram -"
    )
    if adapter_args:
        task.retain(
            f"trim.{rg.ID}",
            source=target.output("trim.txt"),
            path=_report_path(rg.ID, ".cutadapt.txt"),
        )
    return target.output("sorted.cram")


def _mark_library(task, number, library, crams, fasta_files, parameters, image, resources):
    name = f"mark_library_duplicates_{number}"
    options = target_options(resources, "mark_library_duplicates", name)
    # Both merge and markdup have a main thread. Share spare codec threads.
    extra = max(0, options["cores"] - 2)
    merge_threads = extra // 2
    mark_threads = extra - merge_threads
    lanes = {f"lanes/{i}.cram": cram for i, cram in enumerate(crams)}
    staged = {**fasta_files, **lanes}
    target = task.target(
        name,
        inputs=list(staged.values()),
        outputs=["marked.cram", "markdup.json"],
        image=image,
        stage_as=staged,
        **options,
    )
    markdup = [
        "samtools",
        "markdup",
        "-@",
        str(mark_threads),
        "--reference",
        _REFERENCE,
    ]
    if parameters.optical_duplicate_distance is not None:
        markdup.extend(["-d", str(parameters.optical_duplicate_distance)])
    if parameters.mark_supplementary_duplicates:
        markdup.append("-S")
    target << (
        "set -euo pipefail\n"
        f"samtools merge -@ {merge_threads} --reference {_REFERENCE} -u - {' '.join(lanes)} |\n"
        f"  {shlex.join(markdup)} -f markdup.json --json {_CRAM_FORMAT} - marked.cram"
    )
    task.retain(
        f"markdup.{library}",
        source=target.output("markdup.json"),
        path=_report_path(library, ".markdup.json"),
    )
    return target.output("marked.cram")


@task_template
def align_reads(
    *,
    sample_name: str,
    fastq_pairs: Sequence[FastqPair],
    reference: ReferenceBundle,
    parameters: DnaMappingParameters = DnaMappingParameters(),
    image: str | os.PathLike | None = None,
    resources: Mapping[str, Mapping] | None = None,
) -> Task:
    """Build a task that aligns paired-end DNA reads and produces an indexed CRAM.

    The task trims adapters if supplied and marks duplicates within each library.
    It uses the released image unless the caller supplies a local SIF.
    """
    pairs = validate_sample(sample_name, fastq_pairs)
    if not isinstance(reference, ReferenceBundle):
        raise TypeError("reference must be a ReferenceBundle")
    if not isinstance(parameters, DnaMappingParameters):
        raise TypeError("parameters must be DnaMappingParameters")
    if image is None:
        manifest = json.loads(files(__package__).joinpath("image-manifest.json").read_text(encoding="utf-8"))
        if not manifest:
            raise ValueError("This build has no published alignment image. Pass image= with an absolute SIF path.")
        image = manifest["alignment"]["registry_ref"]
    else:
        image = Path(image)
        if not image.is_absolute() or not image.name:
            raise ValueError("image must be an absolute path to the local Apptainer SIF")
    if resources is None:
        resources = {}
    if not isinstance(resources, Mapping) or not all(
        isinstance(v, Mapping) for v in resources.values()
    ):
        raise TypeError("resources must map selector names to gwflow option mappings")

    fasta_files = {_REFERENCE: reference.fasta, _REFERENCE + ".fai": reference.fai}
    reference_files = fasta_files | {
        _REFERENCE + suffix: path
        for suffix, path in zip(BWA_MEM2_SUFFIXES, reference.bwa_indexes, strict=True)
    }
    reads = [mate for pair in pairs for mate in (pair.r1, pair.r2)]
    task = Task(inputs=[*reference_files.values(), *reads])
    interleaver = files(__package__).joinpath("_interleave.py").read_text(encoding="utf-8")
    by_library = defaultdict(list)
    for number, pair in enumerate(pairs):
        sorted_cram = _map_pair(
            task,
            number,
            pair,
            sample_name,
            reference_files,
            parameters,
            image,
            interleaver,
            resources,
        )
        by_library[pair.read_group.LB].append(sorted_cram)

    marked = [
        _mark_library(task, number, lib, crams, fasta_files, parameters, image, resources)
        for number, (lib, crams) in enumerate(by_library.items())
    ]
    if len(marked) == 1:
        final = marked[0]
    else:
        libraries = {f"libraries/{i}.cram": cram for i, cram in enumerate(marked)}
        staged = {**fasta_files, **libraries}
        options = target_options(resources, "merge_libraries", "merge_libraries")
        merge = task.target(
            "merge_libraries",
            inputs=list(staged.values()),
            outputs=["merged.cram"],
            image=image,
            stage_as=staged,
            **options,
        )
        merge << (
            f"samtools merge -@ {options['cores'] - 1} --reference {_REFERENCE} {_CRAM_FORMAT} "
            f"-o merged.cram {' '.join(libraries)}"
        )
        final = merge.output("merged.cram")

    options = target_options(resources, "index_cram", "index_cram")
    index = task.target(
        "index_cram",
        inputs=[final],
        outputs=["alignment.cram.crai"],
        image=image,
        stage_as={"alignment.cram": final},
        **options,
    )
    index << f"samtools index -@ {options['cores'] - 1} alignment.cram alignment.cram.crai"
    task.retain("cram", source=final, path="alignment.cram")
    task.retain("crai", source=index.output("alignment.cram.crai"), path="alignment.cram.crai")
    validate_selectors(resources, task.targets)
    return task
