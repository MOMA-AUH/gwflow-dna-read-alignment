"""Analysis settings supplied by the orchestrator."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DnaMappingParameters:
    minimum_read_length: int
    minimum_adapter_overlap: int
    soft_clip_supplementary_alignments: bool
    optical_duplicate_distance_px: int
    mark_supplementary_duplicates: bool

    def __post_init__(self):
        for field, minimum in (
            ("minimum_read_length", 1),
            ("minimum_adapter_overlap", 1),
            ("optical_duplicate_distance_px", 0),
        ):
            value = getattr(self, field)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{field} must be an integer >= {minimum}")
        for field in ("soft_clip_supplementary_alignments", "mark_supplementary_duplicates"):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")
