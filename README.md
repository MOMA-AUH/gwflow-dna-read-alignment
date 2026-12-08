# gwflow-moma-map-dna

Map paired-end, non-UMI human DNA FASTQs to a prepared reference. Register one gwflow Task per sample. Each Task aligns its read groups with BWA-MEM2, marks duplicates within each library with Samtools, and retains an indexed, coordinate-sorted CRAM 3.0.

## Build and install locally

Use native Apptainer on x86-64 Linux. The calling environment uses Python 3.12 and gwflow 1.x. Pin gwflow to an exact version for validation. The development Conda package is `gwflow-moma-map-dna=0.2.1.dev0=py_0`.

Run the following commands in Bash from the repository root. Set `scratch_root` to an existing absolute directory on shared storage. Choose a directory visible to the frontend and all workers. The image build needs a node with Apptainer build support and read access to Docker Hub and the Conda channels.

```bash
set -euo pipefail
build_dir=$(mktemp -d "${scratch_root:?}/map-dna.XXXXXXXX")
channels=(--override-channels -c MOMA-AUH -c gwforg -c conda-forge)
conda env create -p "$build_dir/tools" -f environment.yml
(cd images/mapping && apptainer build --fakeroot "$build_dir/mapping.sif" Apptainer.def)
export MAPPING_SIF="$build_dir/mapping.sif"
sha256sum "$MAPPING_SIF" | tee "$build_dir/mapping.sif.sha256"
apptainer exec --cleanenv "$MAPPING_SIF" samtools --version

mkdir "$build_dir/source"
cp -R LICENSE README.md pyproject.toml src conda-recipe "$build_dir/source/"
conda run -p "$build_dir/tools" conda-build --no-anaconda-upload "${channels[@]}" \
    --output-folder "$build_dir/channel" "$build_dir/source/conda-recipe"
conda create -y -p "$build_dir/env" --override-channels -c "file://$build_dir/channel" \
    -c MOMA-AUH -c gwforg -c conda-forge \
    'python=3.12' 'gwflow=1.0.0' 'gwflow-moma-map-dna=0.2.1.dev0=py_0'
conda activate "$build_dir/env"
```

The build copy includes working-tree source files. The image definition pins the base image by digest. Its explicit Linux lock pins package URLs and SHA-256 checksums. The image contains the lock at `/opt/mapping.lock`. The source package has an empty image manifest. For published builds, use the digest and SIF checksum from the release. [Release and staging guide](docs/releasing.md)

## Map a sample

Copy the three files from `examples/hpc/` into a shared run directory. Rename `inputs.example.toml` to `inputs.toml`. Enter the FASTQ paths, read groups, reference sidecars, and resource requests. Export `MAPPING_SIF` with the absolute path of the staged SIF. The caller owns sample discovery, the stable Task key, and the result directory. [HPC workflow](examples/hpc/workflow.py) · [Input template](examples/hpc/inputs.example.toml)

```python
mapping = gwf.task(
    map_dna(sample_name=sample_name, fastq_pairs=pairs, reference=reference,
            parameters=DnaMappingParameters(**(profile | overrides)),
            image=sif_path, resources=resources),
    alias="map", key=sample_key, result_dir=f"mapping/{sample_key}",
)
cram = mapping.outputs["cram"]
crai = mapping.outputs["crai"]
```

| Input | Supply |
| --- | --- |
| `ReadGroup(ID, LB, PL, PU)` | Supply a unique ID per read group. Supply the library, platform and platform unit. The SAM header uses `sample_name` for `SM`. |
| `FastqPair(r1, r2, read_group, adapters=None)` | Supply distinct, synchronized FASTQs for each pair. The streaming reader accepts gzip, checks mate names and counts, and accepts conventional `/1` and `/2` names. |
| `Adapters(r1=None, r2=None)` | Supply each known 3′ adapter in read orientation. Either mate can omit its adapter. Use nonempty IUPAC DNA sequences. |
| `ReferenceBundle(fasta, fai, bwa_indexes)` | Declare the uncompressed FASTA, its `.fai`, and the BWA-MEM2 `.0123`, `.amb`, `.ann`, `.bwt.2bit.64`, and `.pac` files. Use the FASTA filename plus the corresponding suffix for each sidecar. Workers stage the files under one basename. |

The caller combines the profile with its overrides before constructing the immutable `DnaMappingParameters`. The example profile uses 20 bases for minimum read length and one base for minimum adapter overlap. It enables soft clipping for supplementary alignments. It sets the optical duplicate distance to 2,500 pixels and enables supplementary duplicate marking. [Mapping profile](examples/hpc/mapping-profile.toml)

Set `bwa_batch_size` under `[mapping_overrides]` to change the number of input bases BWA-MEM2 processes per batch (`-K`). The default of 100 million bases matches the Centers for Common Disease Genomics (CCDG) alignment standard. A fixed batch size helps reproduce mappings across runs with different thread counts. [CCDG alignment standard](https://github.com/CCDG/Pipeline-Standardization/blob/master/PipelineStandard.md#alignment)

Each read group streams through dnaio, Cutadapt, BWA-MEM2, Samtools fixmate and coordinate sort. Cutadapt discards the whole pair when either mate is too short, including runs with no adapters. A failed stage fails the target. Each library combines its read groups before duplicate marking. Independent groups and libraries can run concurrently. A single library supplies the final CRAM directly. A multi-library sample merges its marked CRAMs before indexing.

| Task output | File in the sample result directory |
| --- | --- |
| `cram` | `alignment.cram` |
| `crai` | `alignment.cram.crai` |
| `markdup.<LB>` | `reports/<encoded LB>.markdup.json` for each library |
| `trim.<ID>` | `reports/<encoded ID>.cutadapt.txt` for each read group with a supplied adapter |

Use the output names to pass results downstream. The integration workflow stages both retained alignment files and runs a regional query after mapping intermediates are cleaned. [Downstream example](tests/integration/workflow.py)

## Size and preview jobs

Apply resource overrides in order from `default` to stage to exact target. Exact targets include `map_pair_0` and `mark_library_duplicates_0`. Numbering starts at zero in caller order. Library order follows each library's first read group. Set preparation and completion requests in their own tables.

| Stage | Allocation inside one job |
| --- | --- |
| `map_pair` | Reserve four cores for the streaming reader, Cutadapt, fixmate and sort. BWA uses at least one thread. With fewer than five cores the processes share CPUs. The single-threaded sort buffer uses one eighth of job memory, rounded down to whole MiB. |
| `mark_library_duplicates` | Allow one main thread each for merge and markdup. Divide the remaining cores between their additional codec threads. |
| `merge_libraries`, `index_cram` | Each command uses one main thread and up to `cores - 1` additional threads. |

The local defaults fit a small synthetic reference. Measure peak memory and elapsed time before choosing requests for a human reference. Set `account` or `queue` for the site as needed. From the shared run directory, preview the Task plan.

```bash
gwflow -b slurm run --dry-run --details
```

For a separately authorized run, submit with `gwflow -b slurm run`. Follow its existing submissions with `gwflow -b slurm wait`. Inspect the results with `gwflow -b slurm status --details`.

## Recover a resource failure

Use the exact Task name and submission from the status report. Read the failed submission's stderr. Check the accounting rows for the job and its steps. Record the state, exit code, peak memory and elapsed time.

```bash
gwflow -b slurm status "$task" --details
gwflow -b slurm logs "$task" --details
gwflow -b slurm logs "$submission" --stderr --no-pager
sacct -j "$job_id" --format=JobID,State,ExitCode,ReqMem,MaxRSS,Elapsed,Timelimit
squeue -j "$job_id"
```

If Slurm reports a timeout or out-of-memory failure, adjust the affected target's budget. Confirm inactivity for all affected submissions, including preparation and completion, before retrying. Use accounting and gwflow observations together. If the observations leave a job's state uncertain, resolve its status with the cluster operator.

Preview an ordinary retry with `gwflow -b slurm run "$task" --dry-run --details`. Review the proposed work before submitting it. A walltime-only edit preserves tool commands and allows eligible work to be reused. CPU or memory changes that alter a command can require a fresh sample attempt.

## Validate an installation

Activate the fresh package environment. Run the tests from the repository root. Use a compute allocation with two local workers, a combined 4 GiB worker budget, and extra memory for the frontend.

```bash
python -m unittest discover -s tests/unit -v
python tests/integration/run_local.py --image "$MAPPING_SIF" --workdir "$build_dir/fixture"
```

The fixture creates synthetic data under its work directory. It exercises mapping, mate-validation failures, cleanup, indexed access, reuse, and separate attempts after caller changes. Keep approved production data on the cluster. [Comparison and production benchmarking](docs/benchmarking.md)
