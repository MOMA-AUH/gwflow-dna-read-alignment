# gwflow-dna-read-alignment

Trim and align paired-end, non-UMI DNA reads, then mark duplicates. Register one gwflow task per sample. Each task uses Cutadapt to trim adapters when supplied, aligns its read groups to a prepared reference with BWA-MEM2, and marks duplicates within each library with Samtools. It retains an indexed, coordinate-sorted CRAM 3.0 file.

## Install for a workflow

Install the package in the Python 3.12 environment that runs your workflow. It requires gwflow 1.1.0 or later in the 1.x series. Use native Apptainer on x86-64 Linux.

For a published build, take `task_version`, `task_build`, and `gwflow_version` from the GitHub release notes. Set these variables in Bash. Then install the package in your active workflow environment.

```bash
conda install --override-channels -c MOMA-AUH -c gwforg -c conda-forge \
    "gwflow=${gwflow_version}" "MOMA-AUH::gwflow-dna-read-alignment=${task_version}=${task_build}"
```

The published build records the exact alignment image. On the first preview or run, gwflow pulls the image into its shared cache. Workers use the cached SIF. The default cache is `~/.cache/gwflow/images`. If that path is not shared, set `GWFLOW_IMAGE_CACHE` to a directory at the same path on the frontend and all workers. For a private image, configure Apptainer credentials on the frontend before the first pull. [Released build setup](docs/releasing.md#use-a-released-build)

To use a development checkout, activate your workflow environment with gwflow already installed. Run this command from the root of the task repository. Pass an absolute SIF path as `image=` when you call `align_reads`. To build a SIF from the checkout, follow the [local build instructions](#build-and-test-locally).

```bash
python -m pip install --no-deps .
```

## Use the task in a workflow

In your workflow, call `align_reads` and register the result with your existing `gwf` workflow object. Register one task per sample. Your workflow supplies the sample name, a stable task key, and a result directory.

```python
from gwflow_dna_read_alignment import DnaMappingParameters, align_reads

parameters = DnaMappingParameters(bwa_batch_size=100_000_000)

mapping = gwf.task(
    align_reads(
        sample_name=sample_name,
        fastq_pairs=pairs,
        reference=reference,
        parameters=parameters,
    ),
    alias="map",
    key=sample_key,
    result_dir=f"mapping/{sample_key}",
)
cram = mapping.outputs["cram"]
crai = mapping.outputs["crai"]
```

Use the input types below to define the FASTQ pairs, their read groups and adapters, and the reference files for `align_reads`.

| Input | Supply |
| --- | --- |
| `ReadGroup(ID, LB, PL, PU)` | Supply a unique ID per read group. Supply the library, platform, and platform unit. The SAM header uses `sample_name` for `SM`. |
| `FastqPair(r1, r2, read_group, adapters=None)` | Supply distinct, synchronized FASTQs for each pair. The streaming reader accepts gzip, checks mate names and counts, and accepts conventional `/1` and `/2` names. |
| `Adapters(r1=None, r2=None)` | Supply each known 3′ adapter in read orientation. Either mate can omit its adapter. Use nonempty IUPAC DNA sequences. |
| `ReferenceBundle(fasta, fai, bwa_indexes)` | Pass the uncompressed FASTA path as `fasta` and its `.fai` path as `fai`. Pass `bwa_indexes` as a list or tuple of paths to the five BWA-MEM2 files (`.0123`, `.amb`, `.ann`, `.bwt.2bit.64`, and `.pac`). Use the FASTA filename plus the corresponding suffix for each index file. Workers stage the files under one basename. |

The [complete workflow example](example/workflow.py) uses the [sample inputs](example/inputs.example.toml) to define the sample, FASTQ pairs, reference, and [job requests](#size-and-preview-jobs). It loads mapping settings from a [shared profile](example/mapping-profile.toml) and applies any overrides from the sample inputs.

## `DnaMappingParameters`

Pass a `DnaMappingParameters` object as `parameters` to override specific settings. Every field defaults to `None`, which lets the version of the tool in the SIF choose its own setting. Omit `parameters` to use all tool defaults. The object cannot change after construction.

| Field | Type and allowed values | Effect |
| --- | --- | --- |
| `minimum_read_length` | Integer ≥ 1 | Cutadapt discards the pair if either mate is shorter than this many bases after trimming. The length filter also applies without adapters. |
| `minimum_adapter_overlap` | Integer ≥ 1 | Minimum overlap in bases for Cutadapt to recognize an adapter. This setting applies when you supply an adapter for either mate. |
| `soft_clip_supplementary_alignments` | Boolean | Enables soft clipping for supplementary alignments in BWA-MEM2 (`-Y`). Soft clipping keeps unaligned end bases in the record. |
| `optical_duplicate_distance` | Integer ≥ 0 | Pixel distance for Samtools `markdup` to identify optical duplicates (`-d`). Use `0` to disable optical duplicate detection. |
| `mark_supplementary_duplicates` | Boolean | Tells Samtools `markdup` to mark supplementary alignments of duplicate reads (`-S`). |
| `bwa_batch_size` | Integer from 1 to 2,147,483,647 | Number of input bases that BWA-MEM2 processes per batch (`-K`). |

The example workflow combines `[mapping]` from the shared profile and `[mapping_overrides]` from `inputs.toml` as `DnaMappingParameters(**(profile | overrides))`. Overrides take precedence.

Set a fixed `bwa_batch_size` to help reproduce alignments across runs with different thread counts. When the value is `None`, BWA-MEM2 picks the batch size based on its thread count. The example uses `100_000_000` bases, the value in the Centers for Common Disease Genomics (CCDG) alignment standard. [CCDG alignment standard](https://github.com/CCDG/Pipeline-Standardization/blob/master/PipelineStandard.md#alignment)

## Task outputs

Each read group streams through dnaio, Cutadapt, BWA-MEM2, Samtools fixmate, and coordinate sort. If you set a minimum read length, Cutadapt discards the pair when either mate is too short. A failed stage fails the target. Each library combines its read groups before duplicate marking. Independent groups and libraries can run concurrently. A single library supplies the final CRAM directly. A multi-library sample merges its marked CRAMs before indexing.

| Task output | File in the sample result directory |
| --- | --- |
| `cram` | `alignment.cram` |
| `crai` | `alignment.cram.crai` |
| `markdup.<LB>` | `reports/<encoded LB>.markdup.json` for each library |
| `trim.<ID>` | `reports/<encoded ID>.cutadapt.txt` for each read group with a supplied adapter |

Use the output names to pass results downstream. The integration workflow stages both retained alignment files and runs a regional query after mapping intermediates are cleaned. [Downstream example](tests/integration/workflow.py)

## Size and preview jobs

Use `resources.default` to set requests across stages. Each stage can override those requests for all of its jobs. For example, `resources.mark_library_duplicates` applies to every library's duplicate-marking job. Set preparation and completion requests in their own tables.

| Stage | Allocation inside one job |
| --- | --- |
| `map_pair` | Reserve four cores for the streaming reader, Cutadapt, fixmate, and sort. BWA uses at least one thread. With fewer than five cores, the processes share CPUs. The single-threaded sort buffer uses one-eighth of the job's memory, rounded down to whole MiB. |
| `mark_library_duplicates` | Allow one main thread each for merge and markdup. Divide the remaining cores between their additional codec threads. |
| `merge_libraries`, `index_cram` | Each command uses one main thread and up to `cores - 1` additional threads. |

The local defaults fit a small synthetic reference. Measure peak memory and elapsed time with your production reference and representative reads before choosing resource requests. Set `account` or `queue` for the site as needed. From the shared run directory, preview the task plan.

```bash
gwflow -b slurm run --dry-run --details
```

For a separately authorized run, submit with `gwflow -b slurm run`. Follow its existing submissions with `gwflow -b slurm wait`. Inspect the results with `gwflow -b slurm status --details`.

## Build and test locally

Use this section to build a development package and its SIF from the checkout. The development Conda package is `gwflow-dna-read-alignment=0.2.1.dev0=py_0`.

Run the following commands in Bash from the repository root. Set `scratch_root` to an existing absolute directory on shared storage. Choose a directory visible to the workflow and all workers. Build the image on a node with Apptainer build support and access to Docker Hub and the Conda channels.

```bash
set -euo pipefail
build_dir=$(mktemp -d "${scratch_root:?}/map-dna.XXXXXXXX")
channels=(--override-channels -c MOMA-AUH -c gwforg -c conda-forge)
conda env create -p "$build_dir/tools" -f environment.yml
(cd images/alignment && apptainer build --fakeroot "$build_dir/alignment.sif" Apptainer.def)
export ALIGNMENT_SIF="$build_dir/alignment.sif"
sha256sum "$ALIGNMENT_SIF" | tee "$build_dir/alignment.sif.sha256"
apptainer exec --cleanenv "$ALIGNMENT_SIF" samtools --version

mkdir "$build_dir/source"
cp -R LICENSE README.md pyproject.toml src conda-recipe "$build_dir/source/"
conda run -p "$build_dir/tools" conda-build --no-anaconda-upload "${channels[@]}" \
    --output-folder "$build_dir/channel" "$build_dir/source/conda-recipe"
conda create -y -p "$build_dir/env" --override-channels -c "file://$build_dir/channel" \
    -c MOMA-AUH -c gwforg -c conda-forge \
    'python=3.12' 'gwflow=1.1.0' 'gwflow-dna-read-alignment=0.2.1.dev0=py_0'
conda activate "$build_dir/env"
```

The build copies working-tree sources. The image definition pins the base image by digest and installs the tools in the `alignment` Conda environment. The image includes the locked tool versions and SHA-256 checksums at `/opt/alignment.lock`. The development package has an empty image manifest.

To try the sample workflow with your own inputs, copy the three files from [`example/`](example/) into a shared run directory. Rename `inputs.example.toml` to `inputs.toml`. Fill in the sample, FASTQs, reference files, and job requests. Use the same `ALIGNMENT_SIF` and follow the [Slurm preview steps](#size-and-preview-jobs).

### Validate the local installation

Activate the fresh package environment. Run the tests from the repository root. Use a compute allocation with two local workers, a combined 4 GiB worker budget, and extra memory for the frontend.

```bash
python -m unittest discover -s tests/unit -v
python tests/integration/run_local.py --image "$ALIGNMENT_SIF" --workdir "$build_dir/fixture"
```

The fixture creates synthetic data under its work directory. It checks mapping with tool defaults and with the example profile. It also checks mate-validation failures, cleanup, indexed access, reuse, and separate attempts after caller changes. Keep approved production data on the cluster.
