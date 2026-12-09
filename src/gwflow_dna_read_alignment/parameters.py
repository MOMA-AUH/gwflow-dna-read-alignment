"""Analysis settings supplied by the orchestrator."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DnaMappingParameters:
    """Optional overrides for the tools in the alignment image."""

    minimum_read_length: int | None = None
    minimum_adapter_overlap: int | None = None
    soft_clip_supplementary_alignments: bool | None = None
    optical_duplicate_distance: int | None = None
    mark_supplementary_duplicates: bool | None = None
    bwa_batch_size: int | None = None

    def __post_init__(self):
        for field, minimum in (
            ("minimum_read_length", 1),
            ("minimum_adapter_overlap", 1),
            ("optical_duplicate_distance", 0),
        ):
            value = getattr(self, field)
            if value is not None and (type(value) is not int or value < minimum):
                raise ValueError(f"{field} must be an integer >= {minimum}")
        batch_size = self.bwa_batch_size
        if batch_size is not None and (type(batch_size) is not int or not 1 <= batch_size <= 2_147_483_647):
            raise ValueError("bwa_batch_size must be an integer from 1 to 2147483647")
        for field in ("soft_clip_supplementary_alignments", "mark_supplementary_duplicates"):
            value = getattr(self, field)
            if value is not None and type(value) is not bool:
                raise ValueError(f"{field} must be a boolean")
