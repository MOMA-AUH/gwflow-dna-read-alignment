# Compare mapping results on the cluster

Use a synthetic sample first. Keep approved reads, alignments, logs and decoded records on cluster storage. Use a separate run directory for each comparison. Record the production commit, package version and build, SIF checksum, tool versions, and reference and input checksums.

## Prepare a Slurm preview

Copy `examples/hpc/workflow.py`, `inputs.example.toml`, and `mapping-profile-v1.toml` into a shared run directory. Rename the input file to `inputs.toml`. Enter the staged SIF path in `MAPPING_SIF`. Supply the prepared FASTA, every declared sidecar, and the same FASTQ pairs to both implementations. Use the same sample name, read-group metadata, pair order and library membership.

Use the versioned profile and record each override. Set the site account, queue, and resource requests for the execution, preparation and completion jobs. From the run directory, save the plan.

```bash
set -euo pipefail
gwflow -b slurm run --dry-run --details | tee preview.log
```

Look for one `map_pair_N` per read group and one `mark_library_duplicates_N` per library. Expect a final merge only for multiple libraries. Identify the index and completion jobs. Review the dependency order and resource configuration before scheduling a benchmark.

## Prepare two matched comparisons

Use the non-UMI DNA path from `moma-wgs-pipeline/templates/alignment.py` and its library grouping in `tasks/alignment.py` as the baseline. Record the versions in `input/conda/bwa.yaml` and the values in `input/parameters.json`. Run the baseline commands and the candidate with the same SIF to isolate algorithm differences. If a separate comparison uses a production environment, record the Conda builds and the linked HTSlib version.

1. For the adapter-supplied comparison, fix the baseline's Cutadapt arguments to the known adapter for each supplied mate. Set the same adapters in the caller's input. Record the per-mate arguments. Use paired filtering on the same minimum overlap and length.
2. For the adapter-omitted comparison, omit both adapter arguments in both runs. Keep Cutadapt's minimum-length filter. Include a short mate and its long partner. Record the surviving pair count.
3. For each comparison, keep BWA-MEM2's interleaved input, `-K 100000000`, read group and supplementary-clipping setting identical. Use the same fixmate flags, coordinate sort, library grouping and markdup options. Record the resolved threads and sort buffer.
4. Save the baseline and candidate results in separate directories. Preserve the reference and CRAI beside each CRAM or stage them explicitly. Keep the two adapter comparisons separate.

## Compare decoded outputs

Run the following Bash commands once for each comparison. Set `baseline` and `candidate` to the two CRAM paths, and `ref` to the prepared FASTA. Set `comparison_dir` to a new scratch directory with enough space for two decoded, sorted alignments. Make each input path visible to Apptainer. The commands below assume site mounts already expose those paths.

```bash
set -euo pipefail
mkdir -p "$comparison_dir"
export LC_ALL=C TMPDIR="$comparison_dir"
samtools_in_image() { apptainer exec --cleanenv "$MAPPING_SIF" samtools "$@"; }
for side in baseline candidate; do
    cram=${!side}
    samtools_in_image quickcheck -v "$cram"
    samtools_in_image view -H -T "$ref" "$cram" > "$comparison_dir/$side.header"
    perl -F'\t' -lane 'print join("\t", $F[0], sort @F[1..$#F]) if $F[0] eq "\@RG"' \
        "$comparison_dir/$side.header" | sort > "$comparison_dir/$side.rg"
    samtools_in_image view -T "$ref" "$cram" |
        perl -F'\t' -lane 'print join("\t", @F[0..10], sort @F[11..$#F])' |
        sort > "$comparison_dir/$side.records"
    samtools_in_image flagstat -O json "$cram" > "$comparison_dir/$side.flags"
    samtools_in_image view -T "$ref" -c "$cram" "${region:?set the same covered region}" \
        > "$comparison_dir/$side.indexed-count"
done
for field in rg records flags indexed-count; do
    cmp "$comparison_dir/baseline.$field" "$comparison_dir/candidate.$field"
done
```

The sorted records retain names, flags, positions, CIGARs, mate fields, insert sizes, bases, qualities and all optional tags. Sorting allows equally positioned records and tags to appear in different orders. Inspect the header's reference dictionary and coordinate sort order separately. Record `@PG` provenance differences. An indexed query checks that each CRAI opens its CRAM.

For each library, compare all numeric Samtools markdup metrics. Set `baseline_json` and `candidate_json` to the corresponding reports. The `COMMAND` field records paths and job arguments. Preserve the original reports alongside the comparison.

```bash
jq -S 'del(.COMMAND)' "$baseline_json" > "$comparison_dir/metrics.baseline"
jq -S 'del(.COMMAND)' "$candidate_json" > "$comparison_dir/metrics.candidate"
diff -u "$comparison_dir/metrics.baseline" "$comparison_dir/metrics.candidate"
```

For each trimmed read group, compare input and retained pair counts, per-mate adapter hits, and too-short pair counts. For omitted adapters, check total retained reads and the absence of the trim report. Include fragments with matching endpoints in two read groups of one library and in another library. Match duplicate and mate flags at the record level. Investigate every unexplained difference before accepting either comparison.

## Measure production resources

After separate authorization, benchmark representative, large and unevenly sized read groups with the production reference. Include single- and multi-library samples. Isolate workflow and tool changes before tuning CPU or memory.

Record elapsed time, allocated cores, requested memory, peak RSS, exit status, temporary disk usage and retained bytes per stage. Include staging, sorting, duplicate marking and completion. Distinguish total wall-clock time from cumulative CPU time. Record concurrency limits and whether the reference was cached.

```bash
sacct -j "$job_ids" --units=M \
    --format=JobID,State,ExitCode,AllocCPUS,ReqMem,MaxRSS,Elapsed,TotalCPU,Timelimit
```

Use the busiest representative targets to set site-specific requests. Repeat outliers before adopting new defaults. Store the comparison, inputs' identities, accounting and run manifests with the approved benchmark record.
