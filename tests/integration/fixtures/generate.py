"""Write a deterministic, entirely artificial reference and paired gzip FASTQs."""

import gzip
import random
from pathlib import Path


def generate(directory: Path):
    directory.mkdir()
    rng = random.Random(20261207)
    reference = "".join(rng.choices("ACGT", k=4096))
    (directory / "reference.fa").write_text(">chrSynthetic\n" + reference + "\n")
    # Lane, tile x-coordinate, and (start, R1 insert, R2 insert, tail on each mate).
    # The first fragment in a1, a2 and b1 comes from identical reference coordinates.
    lanes = {
        "s1": (1, [(2300, 80, 80, True, True), (2700, 60, 60, True, True),
                   (3000, 19, 80, True, True)]),
        "a1": (2, [(500, 80, 80, True, True), (1000, 80, 80, True, True),
                   (3000, 80, 19, True, True)]),
        "a2": (3, [(500, 80, 80, False, False), (1500, 80, 80, True, True),
                   (1900, 80, 19, False, False)]),
        "b1": (4, [(500, 80, 80, False, True), (2000, 80, 80, True, True),
                   (3100, 80, 19, False, True)]),
    }
    for lane, (tile_x, fragments) in lanes.items():
        records = [[], []]
        for tile_y, (start, len1, len2, tail1, tail2) in enumerate(fragments, 1):
            name = f"MOMA:1:FLOW:1:1101:{tile_x}:{tile_y}"
            r1 = reference[start:start + len1]
            r2 = reference[start + 220 - len2:start + 220]
            r2 = r2.translate(str.maketrans("ACGT", "TGCA"))[::-1]
            for mate, seq in enumerate((r1 + "AGATCGGAAGAGC" * tail1,
                                        r2 + "CTGTCTCTTATA" * tail2), 1):
                # Break the duplicate-marking quality tie between a1 and a2.
                quality = ("5" if lane == "a2" else "I") * len(seq)
                records[mate - 1].append(f"@{name}/{mate}\n{seq}\n+\n{quality}\n")
        for mate, lines in enumerate(records, 1):
            path = directory / f"{lane}.R{mate}.fastq.gz"
            path.write_bytes(gzip.compress("".join(lines).encode(), mtime=0))
