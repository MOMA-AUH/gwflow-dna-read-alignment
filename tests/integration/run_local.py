"""Test the installed package using gwflow workers inside an x86-64 Linux HPC allocation."""

import argparse
import gzip
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path

from gwf.backends.local import get_socket_path

from assertions import check_baseline, image_command
from evidence import build_evidence
from fixtures.generate import generate


FIXTURE = Path(__file__).resolve().parent
ROOT = FIXTURE.parents[1]
GWFLOW = Path(sys.prefix, "bin", "gwflow")


def gwflow(*args, capture=False, check=True):
    return subprocess.run([GWFLOW, "-b", "local", *args], text=True, check=check,
                          stdout=subprocess.PIPE if capture else None)


def status(selector):
    output = gwflow("status", selector, "--json", capture=True).stdout
    return {row["name"]: row for row in json.loads(output)["tasks"]}


def run_and_wait(selector):
    gwflow("run", selector)
    gwflow("wait", selector, "--interval", "1", "--timeout", "600")


def attempts(selector):
    tasks = status(selector)
    assert tasks, selector
    for row in tasks.values():
        assert row["next_action"] == "reuse" and row["attempt_id"], row
    return {name: row["attempt_id"] for name, row in tasks.items()}


def write_samples(samples):
    Path("samples.json").write_text(json.dumps(samples, indent=2) + "\n")


def check_changes(initial_attempts):
    samples = json.loads(Path("samples.json").read_text())
    single = samples["single"]
    lane = single["pairs"][0]
    changed = {}

    # Each invocation changes exactly one caller input. The first adapter is a
    # shorter exact prefix, so the borderline 60 bp insert survives until the
    # length threshold changes. Only the single sample uses the override.
    for fields, key, value in [(lane["adapters"], "r1", "AGATCGGAAGAG"),
                               (lane["read_group"], "PU", "FC.1.updated"),
                               (single, "overrides", {"minimum_read_length": 65})]:
        fields[key] = value
        write_samples(samples)
        planned = status("map__*")
        assert planned["map__single"]["next_action"] == "run", planned
        assert planned["map__multi"]["next_action"] == "reuse", planned
        run_and_wait("map__single")
        current = attempts("map__*")
        assert current["map__single"] not in {initial_attempts["map__single"], *changed.values()}, current
        assert current["map__multi"] == initial_attempts["map__multi"], current
        changed[key] = current["map__single"]

    run_and_wait("count__single")
    assert Path("results/counts/single/mapped.txt").read_text().strip() == "2"
    return samples, changed


def check_mismatched_mates(samples):
    errors = {"bad_name": "other_fragment/2", "bad_count": "more reads in file 1 than in file 2"}
    invalid = {}
    for key in errors:
        broken = deepcopy(samples["single"])
        lane = broken["pairs"][0]
        lines = gzip.decompress(Path(lane["r2"]).read_bytes()).splitlines(keepends=True)
        if key == "bad_name":
            lines[0] = b"@other_fragment/2\n"
        else:
            del lines[-4:]  # Remove one complete R2 record.
        lane["r2"] = f"data/{key}.R2.fastq.gz"
        Path(lane["r2"]).write_bytes(gzip.compress(b"".join(lines), mtime=0))
        invalid[key] = broken
    write_samples(samples | invalid)
    try:
        gwflow("run", "map__bad_*")
        for key, message in errors.items():
            name = f"map__{key}"
            wait = gwflow("wait", name, "--interval", "1", "--timeout", "600", check=False)
            assert wait.returncode == 1, wait.returncode
            row = status(name)[name]
            assert row["state"] == "failed", row
            log = gwflow("logs", f"{name}__map_pair_0", "--stderr", "--no-pager", capture=True)
            assert message in log.stdout, log.stdout
            assert not any(path.is_file() for path in Path("results/mapping", key).rglob("*"))
    finally:
        write_samples(samples)


def exercise(work, image):
    gwflow("run", "map__*", "--dry-run", "--details")
    run_and_wait("map__*")
    initial = attempts("map__*")
    assert set(initial) == {"map__single", "map__multi", "map__tool_defaults"}, initial
    assert any((work / "work").rglob("*.cram")), "Missing internal CRAM before cleanup"
    gwflow("clean", "map__*", "--delete")
    assert not any((work / "work").rglob("*.cram")), "Internal CRAM survived cleanup"
    assert attempts("map__*") == initial
    run_and_wait("count__*")
    check_baseline(work, image)
    reuse = gwflow("run", capture=True)
    assert "No new jobs were submitted." in reuse.stdout, reuse.stdout
    assert attempts("map__*") == initial
    changed_samples, changed = check_changes(initial)
    check_mismatched_mates(changed_samples)
    return {"baseline_attempts": initial, "changed_attempts": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, type=Path, help="Path to the cluster's Apptainer alignment SIF")
    parser.add_argument("--workdir", required=True, type=Path, help="Empty or new scratch directory")
    args = parser.parse_args()
    if not __debug__:
        parser.error("The fixture requires Python assertions enabled")
    if platform.system() != "Linux" or platform.machine() != "x86_64" or sys.version_info[:2] != (3, 12):
        parser.error("Use native x86-64 Linux with Python 3.12")
    image = args.image.resolve(strict=True)
    if not image.is_file():
        parser.error("--image must name a local SIF file")
    if not os.access(GWFLOW, os.X_OK) or not shutil.which("apptainer"):
        parser.error("Install gwflow in the active Python environment and put apptainer on PATH")
    work = args.workdir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        parser.error("--workdir must be empty")
    os.chdir(work)
    os.environ["FIXTURE_SIF"] = str(image)
    shutil.copy(FIXTURE / "workflow.py", work)
    shutil.copy(ROOT / "examples/hpc/mapping-profile.toml", work)
    samples = json.loads((FIXTURE / "fixtures/samples.json").read_text())
    samples["tool_defaults"] = {**samples["single"], "use_profile": False}
    write_samples(samples)
    generate(work / "data")
    evidence = build_evidence(work, image, ROOT / "images/alignment/conda-linux-64.lock")
    if evidence["image_registry_ref"]:
        os.environ.pop("ALIGNMENT_SIF", None)
        cache = work / "image-cache"
        os.environ["GWFLOW_IMAGE_CACHE"] = str(cache)
    else:
        os.environ["ALIGNMENT_SIF"] = str(image)
    for tool in (("samtools", "faidx"), ("bwa-mem2", "index")):
        subprocess.run(image_command(work, image, *tool, "data/reference.fa"), check=True)
    gwflow("config", "set", "backend", "local")
    with (work / "workers.log").open("w") as log:
        worker = subprocess.Popen([GWFLOW, "-b", "local", "workers", "-n", "2", "--max-memory", "4g"],
                                  stdout=log, stderr=subprocess.STDOUT)
        try:
            socket = get_socket_path(str(work))
            deadline = time.monotonic() + 30
            while not socket.is_socket():
                if worker.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"Local worker startup failed. See {work / 'workers.log'}")
                time.sleep(0.1)
            evidence.update(exercise(work, image))
            if evidence["image_registry_ref"]:
                cached, = cache.glob("*.sif")
                with cached.open("rb") as stream:
                    evidence["cached_sif_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
                assert evidence["cached_sif_sha256"] == evidence["sif_sha256"], cached
        finally:
            worker.terminate()
            worker.wait(timeout=30)
    (work / "fixture-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(f"Fixture passed. Results and logs are in {work}")


if __name__ == "__main__":
    main()
