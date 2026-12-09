"""Build the native SIF or reuse its GHCR fingerprint, then verify digest pulls."""

import base64
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CONTEXT = ROOT / "images/alignment"
NAME = "moma-auh/gwflow-dna-read-alignment"
REGISTRY = f"oras://ghcr.io/{NAME}"
BUILD_OPTIONS = ["--arch", "amd64", "--disable-cache"]
SHA = r"[0-9a-f]{64}"


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def image_inputs(tooling):
    definition = (CONTEXT / "Apptainer.def").read_text()
    bases = re.findall(r"^From:\s*(\S+)$", definition, re.M | re.I)
    if not bases or any(not re.fullmatch(r".+@sha256:" + SHA, base) for base in bases):
        raise ValueError("Each image base must include a SHA-256 digest")
    files = {}
    for path in sorted(CONTEXT.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Image context contains a symlink: {path}")
        if path.is_file():
            files[path.relative_to(CONTEXT).as_posix()] = {
                "sha256": checksum(path), "mode": path.stat().st_mode & 0o777,
            }
    # The build runs inside this directory. Refuse external or ambiguous sources.
    section = ""
    for line in definition.splitlines():
        if line.startswith("%"):
            section = line.strip()
        elif section.startswith("%files"):
            fields = shlex.split(line, comments=True)
            if fields and (section != "%files" or fields[0] not in files):
                raise ValueError(f"Unfingerprinted %files source: {line}")
    return {"platform": "linux/amd64", "base": bases, "files": files,
            "arguments": BUILD_OPTIONS, "tools": tooling}


def build_tools():
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise ValueError("Building requires native x86-64 Linux")
    apptainer = Path(shutil.which("apptainer")).resolve()
    # The pinned DEB uses its bundled SquashFS binary ahead of the host PATH.
    buildcfg = subprocess.check_output([apptainer, "buildcfg"], text=True).splitlines()
    settings = dict(line.split("=", 1) for line in buildcfg if "=" in line)
    squashfs = Path(settings["LIBEXECDIR"]) / "apptainer/bin/mksquashfs"
    return {
        "apptainer": {
            "version": subprocess.check_output([apptainer, "--version"], text=True).strip(),
            "sha256": checksum(apptainer),
        },
        "mksquashfs": {
            "version": subprocess.check_output([squashfs, "-version"], text=True).splitlines()[0],
            "sha256": checksum(squashfs),
        },
    }


def fingerprint(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def resolve(tag):
    credentials = f"{os.environ['GITHUB_ACTOR']}:{os.environ['GH_TOKEN']}".encode()
    query = urlencode({"service": "ghcr.io", "scope": f"repository:{NAME}:pull"})
    token_request = Request(f"https://ghcr.io/token?{query}", headers={
        "Authorization": "Basic " + base64.b64encode(credentials).decode()})
    with urlopen(token_request, timeout=60) as response:
        token = json.load(response)["token"]
    request = Request(f"https://ghcr.io/v2/{NAME}/manifests/{tag}", headers={
        "Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json",
        "Authorization": f"Bearer {token}"})
    try:
        with urlopen(request, timeout=60) as response:
            digest = response.headers["Docker-Content-Digest"]
            actual = "sha256:" + hashlib.sha256(response.read()).hexdigest()
    except HTTPError as error:
        if error.code == 404:
            errors = json.load(error).get("errors", [])
            if errors and all(row["code"] in {"MANIFEST_UNKNOWN", "NAME_UNKNOWN"} for row in errors):
                return None
        raise
    if digest != actual:
        raise ValueError("GHCR manifest does not match the advertised digest")
    return digest


def transfer(command, anonymous=False):
    env = os.environ.copy()
    # No credential file and no cache can satisfy the anonymous verification.
    with tempfile.TemporaryDirectory() as temp:
        if anonymous:
            env = {"PATH": env["PATH"], "HOME": temp, "APPTAINER_CONFIGDIR": temp,
                   "DOCKER_CONFIG": temp}
        else:
            env.update(APPTAINER_DOCKER_USERNAME=env["GITHUB_ACTOR"], APPTAINER_DOCKER_PASSWORD=env["GH_TOKEN"])
        subprocess.run(["apptainer", *command], env=env, check=True)


def pull(ref, path, expected=None, anonymous=False):
    if not re.fullmatch(re.escape(REGISTRY) + "@sha256:" + SHA, ref):
        raise ValueError(f"Expected immutable registry reference: {ref}")
    transfer(["pull", "--disable-cache", str(path), ref], anonymous)
    if expected and checksum(path) != expected:
        raise ValueError("Downloaded SIF differs from the tested bytes")
    test_image(path)


def test_image(path):
    definition = subprocess.check_output(["apptainer", "inspect", "--deffile", str(path)])
    if definition != (CONTEXT / "Apptainer.def").read_bytes():
        raise ValueError("SIF contains a different image definition")
    subprocess.run(["apptainer", "test", "--cleanenv", str(path)], check=True)
    command = ["apptainer", "exec", "--cleanenv", str(path)]
    lock = subprocess.check_output([*command, "cat", "/opt/alignment.lock"])
    if lock != (CONTEXT / "conda-linux-64.lock").read_bytes():
        raise ValueError("SIF contains a different environment lock")
    # Require each executable to start successfully even for older %test scripts.
    for probe in (["bwa-mem2", "version"], ["samtools", "--version-only"], ["cutadapt", "--version"]):
        subprocess.run([*command, *probe], check=True)
    records = subprocess.check_output([*command, "python", "-Ic", """
import dnaio, json, sys
from pathlib import Path
records = [json.loads(p.read_bytes()) for p in (Path(sys.prefix) / "conda-meta").glob("*.json")]
print(json.dumps({row["fn"]: row.get("sha256") for row in records}))
"""], text=True)
    installed = json.loads(records)
    for line in lock.decode().splitlines():
        if line.startswith("https://"):
            url, expected = line.rsplit("#", 1)
            if installed.get(url.rsplit("/", 1)[1]) != expected:
                raise ValueError(f"SIF package differs from the explicit lock: {url}")


def verify(directory):
    saved = json.loads((directory / "candidate.json").read_text())
    inputs = image_inputs(saved["inputs"]["tools"])
    if (saved["inputs"] != inputs or saved["fingerprint"] != fingerprint(inputs)
            or saved["sif_sha256"] != checksum(directory / "alignment.sif")
            or saved["commit"] != os.environ["GITHUB_SHA"]):
        raise ValueError("Saved image identities differ from the tagged source or SIF")
    return saved


def prepare(directory, ci=False):
    image = directory / "alignment.sif"
    if (directory / "candidate.json").exists():
        verify(directory)
        test_image(image)
        return
    directory.mkdir(exist_ok=True, parents=True)
    inputs = image_inputs(build_tools())
    key = fingerprint(inputs)
    digest = None if ci else resolve("build-" + key)
    if digest:
        pull(f"{REGISTRY}@{digest}", image)
    else:
        subprocess.run(["sudo", "apptainer", "build", *BUILD_OPTIONS, str(image), "Apptainer.def"],
                       cwd=CONTEXT, check=True)
        test_image(image)
    saved = {"commit": os.environ["GITHUB_SHA"], "inputs": inputs, "fingerprint": key,
             "sif_sha256": checksum(image), "cache_digest": digest}
    (directory / "candidate.json").write_text(json.dumps(saved, indent=2) + "\n")


def publish(directory):
    saved = verify(directory)
    tag = "build-" + saved["fingerprint"]
    digest = resolve(tag)
    if saved["cache_digest"] and digest != saved["cache_digest"]:
        raise ValueError("The cached image fingerprint now resolves to a different manifest")
    if digest is None:
        transfer(["push", str(directory / "alignment.sif"), f"{REGISTRY}:{tag}"])
        digest = resolve(tag)
    ref = f"{REGISTRY}@{digest}"
    with tempfile.TemporaryDirectory() as temp:
        pull(ref, Path(temp) / "registry.sif", saved["sif_sha256"])
        package = subprocess.check_output([
            "gh", "api", "orgs/MOMA-AUH/packages/container/gwflow-dna-read-alignment"], text=True)
        visibility = json.loads(package)["visibility"]
        if visibility == "public":
            pull(ref, Path(temp) / "anonymous.sif", saved["sif_sha256"], anonymous=True)
        elif visibility not in {"private", "internal"}:
            raise ValueError(f"Unknown GHCR package visibility: {visibility}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"image_ref={ref}\nsif_sha={saved['sif_sha256']}\nfingerprint={saved['fingerprint']}", file=out)


if __name__ == "__main__":
    action, path = sys.argv[1:]
    path = Path(path).resolve()
    if action in {"ci", "prepare"}:
        prepare(path, ci=action == "ci")
    elif action == "publish":
        publish(path)
    elif action == "pull":
        pull(os.environ["IMAGE_REF"], path, os.environ["SIF_SHA"])
    else:
        sys.exit("Expected ci, prepare, publish, or pull")
