import json
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from gwflow import Workflow
from gwflow_dna_read_alignment import (
    Adapters,
    DnaMappingParameters,
    FastqPair,
    ReadGroup,
    ReferenceBundle,
    align_reads,
)


INDEXES = tuple("ref.fa." + suffix for suffix in ("0123", "amb", "ann", "bwt.2bit.64", "pac"))
REFERENCE = ReferenceBundle("ref.fa", "ref.fa.fai", INDEXES)
PARAMETERS = DnaMappingParameters(
    minimum_read_length=20,
    minimum_adapter_overlap=1,
    soft_clip_supplementary_alignments=True,
    optical_duplicate_distance=2500,
    mark_supplementary_duplicates=True,
    bwa_batch_size=100_000_000,
)
PAIR = FastqPair("r1.fq.gz", "r2.fq.gz", ReadGroup("lane1", "lib1", "ILLUMINA", "unit1"))
IMAGE = "/local/alignment.sif"


def build_task(**changes):
    kwargs = dict(
        sample_name="Sample A",
        reference=REFERENCE,
        fastq_pairs=[PAIR],
        parameters=PARAMETERS,
        image=IMAGE,
    )
    return align_reads(**(kwargs | changes))


class InputTests(unittest.TestCase):
    def test_reference_requires_each_matching_sidecar_exactly_once(self):
        for bad in (
            (),
            INDEXES[:-1],
            (*INDEXES[:-1], INDEXES[0]),
            (*INDEXES, "ref.fa.bwt"),
            (*INDEXES[:-1], "other.fa.pac"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ReferenceBundle("ref.fa", "ref.fa.fai", bad)
        with self.assertRaises(ValueError):
            ReferenceBundle("ref.fa", "other.fa.fai", INDEXES)
        reversed_indexes = [Path("sidecars") / name for name in reversed(INDEXES)]
        ref = ReferenceBundle("fasta/ref.fa", "index/ref.fa.fai", reversed_indexes)
        self.assertEqual(ref.bwa_indexes, tuple(Path("sidecars") / name for name in INDEXES))

    def test_sample_and_pair_validation(self):
        for changes in (
            dict(fastq_pairs=[]),
            dict(fastq_pairs=[PAIR, PAIR]),
            dict(sample_name=""),
            dict(sample_name="bad\tSM:value"),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                build_task(**changes)
        for changes in (
            dict(r1=""),
            dict(r2=PAIR.r1),
            dict(r1=None),
            dict(adapters="ACGT"),
            dict(read_group=None),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(PAIR, **changes)
        for field in ("ID", "LB", "PL", "PU"):
            for value in ("", " ", "two\nlines", "embedded\\t"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(PAIR.read_group, **{field: value})

    def test_adapter_sequences(self):
        for mate in ("r1", "r2"):
            for value in ("", " ", "AG{12}", "AC-GT", 10):
                with self.subTest(mate=mate, value=value), self.assertRaises(ValueError):
                    Adapters(**{mate: value})
        self.assertEqual(Adapters(r2="acgtryN").r2, "acgtryN")

    def test_parameter_overrides_are_typed_and_immutable(self):
        with self.assertRaises(FrozenInstanceError):
            PARAMETERS.minimum_read_length = 1
        invalid = {
            "minimum_read_length": (0, "20", True),
            "minimum_adapter_overlap": (0, -1, 1.5),
            "optical_duplicate_distance": (-1, False, "2500"),
            "bwa_batch_size": (0, -1, True, "100000000", 2_147_483_648),
            "mark_supplementary_duplicates": (1, "true"),
            "soft_clip_supplementary_alignments": (0, "false"),
        }
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(PARAMETERS, **{field: value})
        self.assertEqual(
            replace(PARAMETERS, optical_duplicate_distance=0).optical_duplicate_distance, 0
        )


class MappingTests(unittest.TestCase):
    def test_local_image_override_requires_absolute_path(self):
        for image in ("", "alignment.sif", "oras://example/alignment", "/"):
            with self.subTest(image=image), self.assertRaises((ValueError, TypeError)):
                build_task(image=image)

    def test_uses_published_image_unless_caller_supplies_local_image(self):
        reference = "oras://ghcr.io/example/alignment@sha256:" + "a" * 64
        with TemporaryDirectory() as directory:
            package = Path(directory)
            manifest = package / "image-manifest.json"
            manifest.write_text("{}")
            (package / "_interleave.py").write_text("")
            with patch("gwflow_dna_read_alignment.mapping.files", return_value=package):
                with self.assertRaisesRegex(ValueError, "no published alignment image"):
                    build_task(image=None)
                manifest.write_text(json.dumps({"alignment": {"registry_ref": reference}}))
                for override, expected in ((None, reference), (Path(IMAGE), IMAGE)):
                    with self.subTest(override=override):
                        task = build_task(image=override)
                        self.assertEqual({target.image for target in task.targets.values()}, {expected})

    def test_reference_staged_under_one_basename(self):
        staged = build_task().targets["map_pair_0"].stage_as
        self.assertEqual(staged["ref/genome.fa"], REFERENCE.fasta)
        self.assertEqual(staged["ref/genome.fa.fai"], REFERENCE.fai)
        for path in REFERENCE.bwa_indexes:
            suffix = path.name.removeprefix("ref.fa")
            self.assertEqual(staged["ref/genome.fa" + suffix], path)

    def test_long_read_group_and_library_labels(self):
        rg = replace(PAIR.read_group, ID="x" * 255, LB="/" * 100)
        pair = replace(PAIR, read_group=rg, adapters=Adapters(r2="ACGT"))
        task = build_task(fastq_pairs=[pair])
        for key in ("trim." + rg.ID, "markdup." + rg.LB):
            name = Path(task.retained[key][1]).name
            self.assertTrue(name.startswith("!"))
            self.assertLessEqual(len(name.encode()), 255)
        with self.assertRaisesRegex(ValueError, "255"):
            replace(rg, ID="x" * 256)

    def test_optional_adapters_and_retention(self):
        for adapters in (
            None,
            Adapters(),
            Adapters(r1="ACGT"),
            Adapters(r2="TTGA"),
            Adapters(r1="ACGT", r2="TTGA"),
        ):
            with self.subTest(adapters=adapters):
                task = build_task(fastq_pairs=[replace(PAIR, adapters=adapters)])
                expected = {"cram", "crai", "markdup.lib1"}
                if adapters and (adapters.r1 or adapters.r2):
                    expected.add("trim.lane1")
                self.assertEqual(set(task.retained), expected)
                self.assertTrue(all(t.image == IMAGE for t in task.targets.values()))
                self.assertEqual(len(task.targets), 3)
                command = next(t.spec for t in task.targets.values() if "bwa-mem2 mem" in t.spec)
                self.assertIn("--pair-filter=any --minimum-length 20", command)
                self.assertEqual("-a ACGT" in command, bool(adapters and adapters.r1))
                self.assertEqual("-A TTGA" in command, bool(adapters and adapters.r2))

    def test_sample_task_exports_declared_outputs(self):
        pairs = [
            PAIR,
            FastqPair("a/r1", "a/r2", ReadGroup("lane 2", "lib1", "ILLUMINA", "unit2")),
            FastqPair(
                "b/r1", "b/r2", ReadGroup("lane/3", "lib-2", "ILLUMINA", "unit3"), Adapters(r2="A")
            ),
        ]
        task = build_task(fastq_pairs=pairs)
        self.assertEqual(len(task.targets), 7)  # 3 map + 2 mark + 1 merge + 1 index
        expected = {"cram", "crai", "markdup.lib1", "markdup.lib-2", "trim.lane/3"}
        handle = Workflow().task(
            task, key="stable_key", alias="map", result_dir="mapping/stable_key"
        )
        self.assertEqual(handle.outputs.keys(), expected)
        self.assertEqual(
            set(map(Path, task.inputs)),
            {
                REFERENCE.fasta,
                REFERENCE.fai,
                *REFERENCE.bwa_indexes,
                *(p for pair in pairs for p in (pair.r1, pair.r2)),
            },
        )

    def test_effective_parameters_change_computation_commands(self):
        pair = replace(PAIR, adapters=Adapters(r2="TTGA"))

        def commands(params):
            return {
                k: t.spec
                for k, t in build_task(parameters=params, fastq_pairs=[pair]).targets.items()
            }

        original = commands(PARAMETERS)
        for flag in ("--minimum-length 20", "--overlap 1", "-K 100000000", "-Y"):
            self.assertIn(f" {flag} ", original["map_pair_0"])
        self.assertIn(" -d 2500 -S ", original["mark_library_duplicates_0"])
        self.assertIn(
            " -K 50000000 ", commands(replace(PARAMETERS, bwa_batch_size=50_000_000))["map_pair_0"]
        )
        for field, value in dict(
            minimum_read_length=30,
            minimum_adapter_overlap=3,
            optical_duplicate_distance=0,
            soft_clip_supplementary_alignments=False,
            mark_supplementary_duplicates=False,
        ).items():
            with self.subTest(field=field):
                self.assertNotEqual(commands(replace(PARAMETERS, **{field: value})), original)

    def test_unset_parameters_leave_flags_to_the_tools(self):
        pair = replace(PAIR, adapters=Adapters(r2="TTGA"))
        task = align_reads(sample_name="Sample A", reference=REFERENCE, fastq_pairs=[pair], image=IMAGE)
        self.assertEqual(
            {name: target.spec for name, target in task.targets.items()},
            {name: target.spec for name, target in
             build_task(fastq_pairs=[pair], parameters=DnaMappingParameters()).targets.items()},
        )
        mapping = task.targets["map_pair_0"].spec
        for flag in ("--minimum-length", "--overlap", "-K", "-Y"):
            self.assertNotIn(f" {flag} ", mapping)
        self.assertIn(" -A TTGA ", mapping)
        markdup = task.targets["mark_library_duplicates_0"].spec
        for flag in ("-d", "-S"):
            self.assertNotIn(f" {flag} ", markdup)


class ResourceTests(unittest.TestCase):
    def test_default_stage_and_exact_options_control_scheduler_and_commands(self):
        pair = FastqPair("r3", "r4", ReadGroup("lane2", "lib2", "ILLUMINA", "unit2"))
        tasks = build_task(
            fastq_pairs=[PAIR, pair],
            resources={
                "default": {"cores": 4, "memory": "1.5 GiB", "walltime": "03:00:00"},
                "map_pair": {"cores": 10},
                "map_pair_0": {"memory": "8g", "cores": 12},
                "mark_library_duplicates": {"cores": 5},
                "mark_library_duplicates_0": {"cores": 6},
                "index_cram": {"cores": 2},
            },
        ).targets
        for name, cores, mib, bwa_threads in (
            ("map_pair_0", 12, 8192, 8),
            ("map_pair_1", 10, 1536, 6),
        ):
            with self.subTest(target=name):
                target = tasks[name]
                self.assertEqual(
                    target.options, {"cores": cores, "memory": f"{mib}m", "walltime": "03:00:00"}
                )
                self.assertIn(f"bwa-mem2 mem -t {bwa_threads} ", target.spec)
                self.assertIn("samtools fixmate -@ 0 -m -u", target.spec)
                self.assertIn(f"samtools sort -@ 0 -m {mib // 8}M ", target.spec)
        for name, merge_threads, mark_threads in (
            ("mark_library_duplicates_0", 2, 2),
            ("mark_library_duplicates_1", 1, 2),
        ):
            with self.subTest(target=name):
                target = tasks[name]
                self.assertEqual(target.options["cores"], 2 + merge_threads + mark_threads)
                self.assertIn(f"samtools merge -@ {merge_threads} ", target.spec)
                self.assertIn(f"samtools markdup -@ {mark_threads} ", target.spec)
        self.assertIn("samtools merge -@ 3 ", tasks["merge_libraries"].spec)
        self.assertIn("samtools index -@ 1 ", tasks["index_cram"].spec)

    def test_small_budgets_and_walltime_only_change(self):
        original = build_task().targets
        changed = build_task(resources={"default": {"walltime": "05:00:00"}}).targets
        self.assertEqual(
            {name: t.spec for name, t in original.items()},
            {name: t.spec for name, t in changed.items()},
        )
        self.assertTrue(all(t.options["walltime"] == "05:00:00" for t in changed.values()))
        self.assertIn("bwa-mem2 mem -t 1 ", original["map_pair_0"].spec)
        self.assertIn("samtools sort -@ 0 -m 256M ", original["map_pair_0"].spec)
        mark = original["mark_library_duplicates_0"].spec
        self.assertIn("samtools merge -@ 0 ", mark)
        self.assertIn("samtools markdup -@ 0 ", mark)
        self.assertIn("samtools index -@ 0 ", original["index_cram"].spec)

    def test_invalid_budget_or_selector(self):
        for overrides in (
            {"map_pair_999": {}},
            {"map_pairs": {}},
            {"default": {"cores": True}},
            {"map_pair": {"cores": 0}},
            {"map_pair": {"memory": "7m"}},
            {"map_pair": {"memory": "2"}},
            {"default": {"memory": "1.1 MiB"}},
            {"map_pair": 7},
        ):
            with self.subTest(resources=overrides), self.assertRaises((TypeError, ValueError)):
                build_task(resources=overrides)


if __name__ == "__main__":
    unittest.main()
