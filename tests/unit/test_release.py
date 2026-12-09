"""Offline regression tests for fingerprints, conflict handling and build inputs."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import alignment_image
import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        env = patch.dict(os.environ, {
            "IMAGE_REF": alignment_image.REGISTRY + "@sha256:" + "1" * 64, "SIF_SHA": "2" * 64,
            "FINGERPRINT": "3" * 64, "GITHUB_SHA": "4" * 40, "GITHUB_REF_NAME": "v" + release.project_version(),
            "GITHUB_ACTOR": "runner", "GH_TOKEN": "fixture",
        })
        env.start()
        self.addCleanup(env.stop)

    def test_reuse_requires_successful_pr_evidence_for_the_merged_tree(self):
        source, head, tree = "4" * 40, "5" * 40, "6" * 40
        pr = {"number": 7, "merged_at": "2026-01-01T00:00:00Z", "merge_commit_sha": source,
              "base": {"ref": "master"}, "head": {"sha": head, "repo": {"id": 9}}}
        run = {"id": 21, "run_attempt": 2, "head_sha": head, "head_repository": {"id": 9},
               "event": "pull_request", "conclusion": "success"}
        evidence = f"installed-package-evidence-7-{tree}-2"

        for overrides, artifact, expected in (
            ({}, {"name": evidence, "expired": False}, 21),
            ({}, {"name": evidence.replace(tree, "8" * 40), "expired": False}, None),
            ({}, {"name": evidence.removesuffix("2") + "1", "expired": False}, None),
            ({}, {"name": evidence, "expired": True}, None),
            ({"conclusion": "failure"}, {"name": evidence, "expired": False}, None),
            ({"head_repository": {"id": 10}}, {"name": evidence, "expired": False}, None),
        ):
            with self.subTest(overrides=overrides, artifact=artifact):
                responses = {
                    f"commits/{source}/pulls?page=1&per_page=100": [pr],
                    f"actions/workflows/ci.yml/runs?event=pull_request&status=success&head_sha={head}&page=1&per_page=100":
                        {"workflow_runs": [dict(run, **overrides)]},
                    f"actions/runs/21/artifacts?name={evidence}&page=1&per_page=100": {"artifacts": [artifact]},
                }
                with patch.object(release, "api", side_effect=responses.__getitem__):
                    self.assertEqual(release.matching_pr_ci(source, "master", tree), expected)

    def test_pr_lookup_failure_leaves_full_qualification_enabled(self):
        output = self.work / "output"
        output.touch()
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "GITHUB_REF_NAME": "master", "SOURCE_TREE": "6" * 40}):
            with patch.object(release, "api", side_effect=URLError("fixture")), redirect_stdout(io.StringIO()):
                release.reuse_pr_ci()
        self.assertEqual(output.read_text(), "")

    def test_build_uses_working_tree_and_injects_only_the_copy(self):
        fake = self.work / "conda"
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "build" and "--no-anaconda-upload" in args
assert "pkg_format: 2" in Path(os.environ["CONDARC"]).read_text()
directory = Path(args[args.index("--output-folder") + 1], "noarch")
source = Path(args[-1]).parent
assert list(source.glob("src/gwflow_dna_read_alignment/*.py"))
manifest = source / "src/gwflow_dna_read_alignment/image-manifest.json"
assert json.loads(manifest.read_text()) == {"alignment": {
    "registry_ref": os.environ["IMAGE_REF"], "sif_sha256": os.environ["SIF_SHA"]}}
directory.mkdir(parents=True)
(directory / "test.conda").write_bytes(b"synthetic build")
""")
        fake.chmod(0o755)
        env = dict(os.environ, PATH=f"{self.work}:{os.environ['PATH']}")
        subprocess.run(["bash", ROOT / "scripts/build-package.sh", self.work / "out"], check=True, env=env)
        self.assertEqual((self.work / "out/test.conda").read_bytes(), b"synthetic build")
        self.assertEqual(json.loads((ROOT / "src/gwflow_dna_read_alignment/image-manifest.json").read_text()), {})

    def test_fingerprint_covers_image_files_tools_and_arguments(self):
        context = self.work / "context"
        shutil.copytree(alignment_image.CONTEXT, context)
        with patch.object(alignment_image, "CONTEXT", context):
            def key(version="A"):
                return alignment_image.fingerprint(alignment_image.image_inputs({"tool": version}))
            first = key()
            self.assertNotEqual(first, key("B"))
            with patch.object(alignment_image, "BUILD_OPTIONS", ["--arch", "amd64", "--reproducible"]):
                self.assertNotEqual(first, key())
            (self.work / "pyproject.toml").write_text("version = '9.9.9'")
            self.assertEqual(first, key())
            lock = context / "conda-linux-64.lock"
            lock.write_bytes(lock.read_bytes() + b"# change\n")
            self.assertNotEqual(first, key())
            definition = context / "Apptainer.def"
            definition.write_text(definition.read_text() + "\n%files\n  ../pyproject.toml /opt/out\n")
            with self.assertRaisesRegex(ValueError, "Unfingerprinted"):
                key()

    def test_only_confirmed_missing_manifest_permits_a_build(self):
        for status, code in [(404, "MANIFEST_UNKNOWN"), (404, "NAME_UNKNOWN"), (404, "DENIED"),
                             (401, "UNAUTHORIZED"), (403, "DENIED"), (429, "TOOMANYREQUESTS"), (500, "UNKNOWN")]:
            with self.subTest(status=status, code=code):
                token = io.BytesIO(b'{"token":"fixture"}')
                error = HTTPError("https://registry.invalid", status, "", {},
                                  io.BytesIO(json.dumps({"errors": [{"code": code}]}).encode()))
                with patch.object(alignment_image, "urlopen", side_effect=[token, error]):
                    if code in {"MANIFEST_UNKNOWN", "NAME_UNKNOWN"}:
                        self.assertIsNone(alignment_image.resolve("build-test"))
                    else:
                        with self.assertRaises(HTTPError):
                            alignment_image.resolve("build-test")

    def test_saved_package_is_bound_to_commit_image_and_tested_bytes(self):
        path = self.work / f"{release.PACKAGE}-{release.project_version()}-py_0.conda"
        path.write_bytes(b"synthetic")
        expected = release.metadata(self.work, save=True)
        self.assertEqual(expected, release.metadata(self.work))
        with patch.dict(os.environ, {"SIF_SHA": "5" * 64}):
            with self.assertRaisesRegex(ValueError, "differ"):
                release.metadata(self.work)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "differ"):
            release.metadata(self.work)

    def test_channel_versions_exclude_prereleases_and_deduplicate_floor(self):
        def selected(versions):
            data = {"files": [{"version": v, "basename": "noarch/gwflow-" + v, "labels": ["main"]}
                              for v in versions]}
            with patch.object(release, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
                with redirect_stdout(io.StringIO()) as output:
                    release.versions()
                return output.getvalue().splitlines()
        self.assertEqual(selected(["1.0.0", "1.1.0", "1.2.0rc1", "2.0.0"]), ["1.1.0"])
        self.assertEqual(selected(["1.1.0", "1.10.0", "1.9.0", "1.12.0.dev1"]), ["1.1.0", "1.10.0"])
