"""Stream synchronized FASTQ records inside the alignment image."""

import sys

import dnaio


def interleave(r1, r2):
    with (
        dnaio.open(r1, r2, fileformat="fastq", open_threads=0) as pairs,
        dnaio.open(sys.stdout.buffer, mode="w", fileformat="fastq", interleaved=True) as output,
    ):
        # dnaio checks counts and structure, but accepts any trailing 1/2 difference.
        # BWA -p requires identical IDs after it removes conventional /1 and /2.
        for read1, read2 in pairs:
            id1 = read1.name.split(maxsplit=1)[0].removesuffix("/1")
            id2 = read2.name.split(maxsplit=1)[0].removesuffix("/2")
            if id1 != id2:
                raise ValueError(f"Unsynchronized FASTQ mates: {read1.name!r}, {read2.name!r}")
            output.write(read1, read2)


if __name__ == "__main__":
    interleave(*sys.argv[1:])
