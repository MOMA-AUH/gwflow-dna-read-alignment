"""Verify the baseline outputs of the installed workflow using the alignment image."""

import json
import re
import subprocess


def image_command(work, image, *args):
    return ["apptainer", "exec", "--cleanenv", "--bind", f"{work}:/fixture",
            "--pwd", "/fixture", str(image), *args]


def check_sample(work, image, key, read_groups, expected, duplicate_counts, trimmed):
    root = work / "results/mapping" / key
    expected_reports = {f"{lib}.markdup.json" for lib in duplicate_counts}
    expected_reports.update(f"{rg}.cutadapt.txt" for rg in trimmed)
    files = {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}
    expected_files = {"alignment.cram", "alignment.cram.crai"}
    expected_files.update("reports/" + name for name in expected_reports)
    assert files == expected_files, files
    for lib, count in duplicate_counts.items():
        metrics = json.loads((root / "reports" / f"{lib}.markdup.json").read_text())
        assert metrics["DUPLICATE TOTAL"] == count, (lib, metrics)
        assert metrics["DUPLICATE PAIR OPTICAL"] == count, (lib, metrics)
        written = sum(2 for _, group, *_ in expected if read_groups[group][0] == lib)
        assert metrics["READ"] == metrics["WRITTEN"] == written, (lib, metrics)
    for rg in trimmed:
        report = (root / "reports" / f"{rg}.cutadapt.txt").read_text()
        assert re.search(r"Total read pairs processed:\s+3\b", report), rg
        assert re.search(r"Pairs that were too short:\s+1\b", report), rg
        assert re.search(r"Pairs written \(passing filters\):\s+2\b", report), rg

    cram = root / "alignment.cram"
    with cram.open("rb") as stream:
        assert stream.read(6) == b"CRAM\x03\x00", cram
    assert (root / "alignment.cram.crai").stat().st_size > 0
    cmd = image_command(work, image, "samtools", "view", "-h", "-T",
                        "data/reference.fa", str(cram.relative_to(work)), "chrSynthetic:1-4096")
    sam = subprocess.check_output(cmd, text=True)
    assert any(line.startswith("@HD\t") and "SO:coordinate" in line.split("\t")
               for line in sam.splitlines()), "Missing coordinate sort order in @HD"
    observed_groups = {}
    observed = {}
    positions = []
    for line in sam.splitlines():
        fields = line.split("\t")
        if fields[0] == "@RG":
            tags = dict(field.split(":", 1) for field in fields[1:])
            assert tags["ID"] not in observed_groups, tags
            observed_groups[tags["ID"]] = (tags["LB"], tags["PU"], tags["SM"], tags["PL"])
        if line.startswith("@"):
            continue
        name, raw_flags, contig, pos = fields[:4]
        flags = int(raw_flags)
        assert contig == "chrSynthetic" and fields[6] == "=", line
        assert flags & 1 and not flags & (4 | 8 | 256 | 512 | 2048), line
        assert bool(flags & 64) != bool(flags & 128), line
        mate = 1 if flags & 64 else 2
        assert bool(flags & 16) == (mate == 2), line
        assert bool(flags & 32) == (mate == 1), line
        assert int(fields[8]) == (220 if mate == 1 else -220), line
        assert (int(pos) < int(fields[7])) == (mate == 1), line
        positions.append(int(pos))
        tags = dict((tag[:2], tag[5:]) for tag in fields[11:])
        mates = observed.setdefault(name, {})
        assert mate not in mates, line
        mates[mate] = (tags["RG"], len(fields[9]), bool(flags & 1024))

    assert positions == sorted(positions), positions
    assert observed_groups == read_groups, observed_groups
    truth = {
        f"MOMA:1:FLOW:1:1101:{suffix}": {1: (rg, len1, dup), 2: (rg, len2, dup)}
        for suffix, rg, len1, len2, dup in expected
    }
    assert observed == truth, (observed, truth)
    count = int((work / "results/counts" / key / "mapped.txt").read_text())
    assert count == len(expected) * 2, count
    # The full CRAM must also exclude filtered pairs that might otherwise be unmapped.
    cmd = image_command(work, image, "samtools", "view", "-c", "-T", "data/reference.fa",
                        str(cram.relative_to(work)))
    assert int(subprocess.check_output(cmd, text=True)) == count


def check_baseline(work, image):
    check_sample(
        work, image, "single", {"s1": ("libS", "FC.1", "DonorS", "ILLUMINA")},
        [("1:1", "s1", 80, 92, False), ("1:2", "s1", 60, 72, False)],
        {"libS": 0}, {"s1"},
    )
    check_sample(
        work, image, "multi",
        {"a1": ("libA", "FC.2", "DonorM", "ILLUMINA"),
         "a2": ("libA", "FC.3", "DonorM", "ILLUMINA"),
         "b1": ("libB", "FC.4", "DonorM", "ILLUMINA")},
        [("2:1", "a1", 80, 80, False), ("2:2", "a1", 80, 80, False),
         ("3:1", "a2", 80, 80, True), ("3:2", "a2", 93, 92, False),
         ("4:1", "b1", 80, 80, False), ("4:2", "b1", 93, 80, False)],
        {"libA": 2, "libB": 0}, {"a1", "b1"},
    )
    root = work / "results/mapping/tool_defaults"
    report = (root / "reports/s1.cutadapt.txt").read_text()
    assert re.search(r"Pairs written \(passing filters\):\s+3\b", report), report
    metrics = json.loads((root / "reports/libS.markdup.json").read_text())
    assert metrics["READ"] == metrics["WRITTEN"] == 6, metrics
    cmd = image_command(work, image, "samtools", "view", "-c", "-T", "data/reference.fa",
                        "results/mapping/tool_defaults/alignment.cram")
    assert int(subprocess.check_output(cmd, text=True)) == 6
