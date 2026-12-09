"""Cross-check Conda's installed record, import location and embedded image identity."""

import hashlib
import json
import os
import sys
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

artifact, gwflow_version, mode = sys.argv[1:]
artifact = Path(artifact)
package = "gwflow-dna-read-alignment"
record_path, = Path(sys.prefix, "conda-meta").glob(f"{package}-*.json")
record = json.loads(record_path.read_text())
url = urlparse(record["url"])
digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
expected_manifest = {}
if os.environ.get("IMAGE_REF"):
    expected_manifest["alignment"] = {
        "registry_ref": os.environ["IMAGE_REF"], "sif_sha256": os.environ["SIF_SHA"]
    }
manifest = Path(files("gwflow_dna_read_alignment") / "image-manifest.json")
if not (record["name"] == package and record["subdir"] == "noarch"
        and record["fn"] == artifact.name == f"{package}-{record['version']}-{record['build']}.conda"
        and record["sha256"] == digest and version(package) == record["version"]
        and version("gwflow") == gwflow_version and sys.version_info[:2] == (3, 12)
        and manifest.is_relative_to(Path(sys.prefix).resolve())
        and json.loads(manifest.read_text()) == expected_manifest):
    sys.exit("Installed identities differ from the selected package, environment, or image")
if mode == "channel":
    if (url.netloc != "conda.anaconda.org"
            or url.path.lower() != f"/moma-auh/noarch/{artifact.name}".lower()):
        sys.exit(f"Unexpected channel origin {url.geturl()}")
elif url.scheme != "file":
    sys.exit(f"Unexpected local package origin {url.geturl()}")
print(f"{artifact.name} {digest} | gwflow {gwflow_version} | {manifest}")
