"""Identify the installed Conda distribution and the SIF used by the fixture."""

import hashlib
import json
import platform
import subprocess
import sys
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path

from assertions import image_command


def build_evidence(work, image, lock):
    package = "gwflow-dna-read-alignment"
    package_root = files("gwflow_dna_read_alignment")
    assert Path(package_root).resolve().is_relative_to(Path(sys.prefix).resolve()), package_root
    with image.open("rb") as stream:
        image_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    manifest = json.loads(package_root.joinpath("image-manifest.json").read_text())
    if manifest:
        assert manifest["alignment"]["sif_sha256"] == image_sha, manifest

    def run_image(*args):
        return subprocess.check_output(image_command(work, image, *args))

    assert run_image("cat", "/opt/alignment.lock") == lock.read_bytes(), "Embedded image lock differs"
    tools = {}
    image_packages = {}
    for tool, option, expected in (("bwa-mem2", "version", "2.3"),
                                   ("samtools", "--version-only", "1.22.1"),
                                   ("cutadapt", "--version", "5.1")):
        tools[tool] = run_image(tool, option).decode().strip()
        # The BWA executable's version banner can differ from its package version.
        record = json.loads(run_image("python", "-Ic", """
import sys
from pathlib import Path

path, = Path(sys.prefix, "conda-meta").glob(f"{sys.argv[1]}-[0-9]*.json")
print(path.read_text())
""", tool))
        assert record["name"] == tool and record["version"] == expected, record
        image_packages[tool] = {"version": record["version"], "build": record["build"]}

    packages = {}
    for name in ("gwflow", "gwf", package):
        path, = Path(sys.prefix, "conda-meta").glob(f"{name}-{version(name)}-*.json")
        record = json.loads(path.read_text())
        packages[name] = {key: record[key] for key in ("version", "build", "fn", "sha256")}
    return {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "gwflow": version("gwflow"),
        package: version(package),
        "host_conda_packages": packages,
        "apptainer": subprocess.check_output(["apptainer", "--version"], text=True).strip(),
        "image_tools": tools,
        "image_conda_packages": image_packages,
        "sif_sha256": image_sha,
        "image_registry_ref": manifest.get("alignment", {}).get("registry_ref"),
    }
