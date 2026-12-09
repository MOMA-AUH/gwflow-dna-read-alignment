"""Inputs supplied by the calling workflow. Relative paths belong to its working directory."""

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


BWA_MEM2_SUFFIXES = (".0123", ".amb", ".ann", ".bwt.2bit.64", ".pac")


def _file_path(value: str | os.PathLike, field: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise TypeError(f"{field} must be a file path")
    path = Path(value)
    if not path.name or path.name == ".." or "\0" in str(path):
        raise ValueError(f"{field} must name a file")
    return path


def _sam_value(value: str, field: str) -> None:
    # BWA interprets backslash escapes inside -R even when the shell quotes it.
    if (
        not isinstance(value, str)
        or not value.strip()
        or not re.fullmatch(r"[ -~]+", value)
        or "\\" in value
    ):
        raise ValueError(f"{field} must be nonempty printable SAM text without backslashes")


@dataclass(frozen=True)
class ReadGroup:
    """SAM header values for this pair. align_reads supplies SM from sample_name."""

    ID: str
    LB: str
    PL: str
    PU: str

    def __post_init__(self):
        for field in ("ID", "LB", "PL", "PU"):
            _sam_value(getattr(self, field), field)
        if len(self.ID) > 255:
            raise ValueError("BWA-MEM2 read-group IDs must fit in 255 ASCII bytes")


@dataclass(frozen=True)
class Adapters:
    """Optional 3′ adapter sequences, each written in its mate's read orientation."""

    r1: str | None = None
    r2: str | None = None

    def __post_init__(self):
        for field in ("r1", "r2"):
            seq = getattr(self, field)
            if seq is not None and (
                not isinstance(seq, str)
                or not re.fullmatch("[ACGTRYSWKMBDHVNacgtryswkmbdhvn]+", seq)
            ):
                raise ValueError(f"Adapter {field} must be a nonempty IUPAC DNA sequence or None")


@dataclass(frozen=True)
class FastqPair:
    """Paired FASTQ files, read-group metadata, and optional per-mate adapters."""

    r1: Path | str
    r2: Path | str
    read_group: ReadGroup
    adapters: Adapters | None = None

    def __post_init__(self):
        for field in ("r1", "r2"):
            object.__setattr__(self, field, _file_path(getattr(self, field), field))
        if self.r1 == self.r2:
            raise ValueError("R1 and R2 must name distinct files")
        if not isinstance(self.read_group, ReadGroup):
            raise TypeError("read_group must be a ReadGroup")
        if self.adapters is not None and not isinstance(self.adapters, Adapters):
            raise TypeError("adapters must be an Adapters instance or None")


@dataclass(frozen=True)
class ReferenceBundle:
    """An uncompressed FASTA, its .fai, and the five files from bwa-mem2 index."""

    fasta: Path | str
    fai: Path | str
    bwa_indexes: Sequence[Path | str]

    def __post_init__(self):
        fasta = _file_path(self.fasta, "fasta")
        fai = _file_path(self.fai, "fai")
        if fai.name != fasta.name + ".fai":
            raise ValueError(f"FASTA index must be named {fasta.name}.fai")
        if isinstance(self.bwa_indexes, (str, bytes)) or not isinstance(self.bwa_indexes, Sequence):
            raise TypeError("bwa_indexes must be a sequence of sidecar paths")
        paths = [_file_path(p, "bwa_indexes") for p in self.bwa_indexes]
        by_name = {path.name: path for path in paths}
        expected = [fasta.name + suffix for suffix in BWA_MEM2_SUFFIXES]
        if len(paths) != len(expected) or by_name.keys() != set(expected):
            raise ValueError(f"BWA-MEM2 indexes must include exactly {', '.join(expected)}")
        object.__setattr__(self, "fasta", fasta)
        object.__setattr__(self, "fai", fai)
        object.__setattr__(self, "bwa_indexes", tuple(by_name[name] for name in expected))


def validate_sample(sample_name: str, fastq_pairs: Sequence[FastqPair]) -> tuple[FastqPair, ...]:
    _sam_value(sample_name, "sample_name")
    pairs = tuple(fastq_pairs)
    if not pairs:
        raise ValueError("A sample needs at least one FASTQ pair")
    if not all(isinstance(pair, FastqPair) for pair in pairs):
        raise TypeError("fastq_pairs must contain FastqPair instances")
    if len({pair.read_group.ID for pair in pairs}) != len(pairs):
        raise ValueError("Read-group IDs must be unique within a sample")
    return pairs
