"""Analysis settings supplied by the orchestrator."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DnaMappingParameters:
    minimum_read_length: int
    minimum_adapter_overlap: int
    soft_clip_supplementary_alignments: bool
    optical_duplicate_distance: int
    mark_supplementary_duplicates: bool
    # BWA-MEM2 -K fixes the batch size for reproducible mapping across thread counts.
    # Callers can override the default, which matches the CCDG alignment standard.
    bwa_batch_size: int = 100_000_000

    def __post_init__(self):
        for field, minimum in (
            ("minimum_read_length", 1),
            ("minimum_adapter_overlap", 1),
            ("optical_duplicate_distance", 0),
        ):
            value = getattr(self, field)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{field} must be an integer >= {minimum}")
        if type(self.bwa_batch_size) is not int or not 1 <= self.bwa_batch_size <= 2_147_483_647:
            raise ValueError("bwa_batch_size must be an integer from 1 to 2147483647")
        for field in ("soft_clip_supplementary_alignments", "mark_supplementary_duplicates"):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")
