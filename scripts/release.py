"""Validate release provenance and compare each published identity before reuse."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from alignment_image import REGISTRY, ROOT, SHA, checksum

PACKAGE = "gwflow-dna-read-alignment"
ORG = "MOMA-AUH"
MIN_GWFLOW = "1.1.0"


def api(path, missing=False):
    request = Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json"})
    try:
        with urlopen(request, timeout=60) as response:
            return json.load(response)
    except HTTPError as error:
        if missing and error.code == 404:
            return None
        raise


def pages(path, key, **filters):
    for page in range(1, 10000):
        query = urlencode(dict(filters, page=page, per_page=100))
        response = api(f"{path}?{query}")
        data = response if key is None else response[key]
        yield from data
        if len(data) < 100:
            return
    raise ValueError(f"Too many pages: {path}")


def project_version():
    with (ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]["version"]


def matching_pr_ci(source, branch, tree):
    for pr in pages(f"commits/{source}/pulls", None):
        if (not pr["merged_at"] or pr["merge_commit_sha"] != source
                or pr["base"]["ref"] != branch or not pr["head"]["repo"]):
            continue
        runs = pages("actions/workflows/ci.yml/runs", "workflow_runs",
                     event="pull_request", status="success", head_sha=pr["head"]["sha"])
        for run in runs:
            head_repo = run.get("head_repository") or {}
            if (run["event"] != "pull_request" or run["conclusion"] != "success"
                    or run["head_sha"] != pr["head"]["sha"] or head_repo.get("id") != pr["head"]["repo"]["id"]):
                continue
            evidence = f"installed-package-evidence-{pr['number']}-{tree}-{run['run_attempt']}"
            artifacts = pages(f"actions/runs/{run['id']}/artifacts", "artifacts", name=evidence)
            if any(row["name"] == evidence and not row["expired"] for row in artifacts):
                return run["id"]
    return None


def reuse_pr_ci():
    env = os.environ
    try:
        run = matching_pr_ci(env["GITHUB_SHA"], env["GITHUB_REF_NAME"], env["SOURCE_TREE"])
    except (URLError, TimeoutError) as error:
        print(f"Could not look up PR qualification. Running full CI. {error}")
        return
    if run is not None:
        with open(env["GITHUB_OUTPUT"], "a") as out:
            print(f"run_id={run}", file=out)
        with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
            url = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{run}"
            print(f"Reused [PR qualification]({url}) for Git tree `{env['SOURCE_TREE']}`.", file=summary)


def guard():
    env = os.environ
    tag = env["GITHUB_REF_NAME"]
    source = env["GITHUB_SHA"]
    branch = env["DEFAULT_BRANCH"]
    if (env["GITHUB_REF"] != "refs/tags/" + tag or env["PROTECTED"] != "true"
            or tag != "v" + project_version() or not re.fullmatch(r"v[0-9][A-Za-z0-9.+_-]*", tag)):
        raise ValueError("The protected tag must equal v followed by the package version")
    for args in (["rev-parse", "HEAD"], ["rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"]):
        if subprocess.check_output(["git", *args], text=True).strip() != source:
            raise ValueError("The checked-out commit and tag must match the event")
    subprocess.run(["git", "merge-base", "--is-ancestor", source, f"refs/remotes/origin/{branch}"], check=True)
    ci_run = None
    for run in pages("actions/workflows/ci.yml/runs", "workflow_runs", branch=branch, head_sha=source, event="push"):
        if (run["head_sha"] != source or run["head_branch"] != branch or run["event"] != "push"
                or run["conclusion"] != "success" or run["head_repository"]["full_name"] != env["GITHUB_REPOSITORY"]):
            continue
        jobs = pages(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs")
        if any(job["name"] == "mapping-ci" and job["conclusion"] == "success" for job in jobs):
            ci_run = run["id"]
            break
    if not ci_run:
        raise ValueError("Missing successful default-branch push CI and mapping-ci for the tagged commit")
    with open(env["GITHUB_OUTPUT"], "a") as out:
        print(f"ci={ci_run}", file=out)


def saved_artifact(name):
    env = os.environ
    rows = list(pages(f"actions/runs/{env['GITHUB_RUN_ID']}/artifacts", "artifacts", name=name))
    if len(rows) > 1 or any(row["name"] != name or row["expired"] or not row.get("digest") for row in rows):
        raise ValueError(f"Ambiguous, expired or unverified artifact: {name}")
    with open(env["GITHUB_OUTPUT"], "a") as out:
        print("id=" + (str(rows[0]["id"]) if rows else ""), file=out)


def versions():
    from packaging.version import Version
    with urlopen("https://api.anaconda.org/package/MOMA-AUH/gwflow", timeout=60) as response:
        data = json.load(response)
    available = {row["version"] for row in data["files"]
                 if "main" in row["labels"] and row["basename"].startswith(("noarch/", "linux-64/"))
                 and re.fullmatch(r"1(?:\.\d+)+(?:\.post\d+)?", row["version"])}
    if MIN_GWFLOW not in available:
        raise ValueError(f"The MOMA-AUH channel lacks gwflow {MIN_GWFLOW}")
    for version in sorted({MIN_GWFLOW, max(available, key=Version)}, key=Version):
        print(version)


def metadata(directory, save=False):
    artifact, = directory.glob("*.conda")
    env = os.environ
    version = project_version()
    ref = env["IMAGE_REF"]
    sha = env["SIF_SHA"]
    fingerprint = env["FINGERPRINT"]
    tag = env["GITHUB_REF_NAME"]
    source = env["GITHUB_SHA"]
    name = re.fullmatch(re.escape(f"{PACKAGE}-{version}-") + r"([A-Za-z0-9_.]+)\.conda", artifact.name)
    if (not name or tag != "v" + version or not re.fullmatch(re.escape(REGISTRY) + "@sha256:" + SHA, ref)
            or not re.fullmatch(SHA, sha) or not re.fullmatch(SHA, fingerprint)
            or not re.fullmatch(r"[a-f0-9]{40}", source)):
        raise ValueError("Invalid release inputs or Conda filename")
    identity = {"package": PACKAGE, "version": version, "build": name[1], "tag": tag, "source": source,
                "filename": artifact.name, "conda_sha256": checksum(artifact), "image_ref": ref,
                "fingerprint": fingerprint, "sif_sha256": sha}
    path = directory / "release.json"
    sums = directory / "SHA256SUMS"
    line = f"{identity['conda_sha256']}  {artifact.name}\n{sha}  alignment.sif\n"
    if save:
        with path.open("x") as stream:
            stream.write(json.dumps(identity, indent=2) + "\n")
        with sums.open("x") as stream:
            stream.write(line)
    elif json.loads(path.read_text()) != identity or sums.read_text() != line:
        raise ValueError("Saved release identities differ from the run or files")
    return identity


def channel_matches(identity):
    dist = "/".join(quote(part, safe="") for part in
                    (ORG, PACKAGE, identity["version"], "noarch", identity["filename"]))
    try:
        with urlopen(f"https://api.anaconda.org/dist/{dist}", timeout=60) as response:
            record = json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    if (record["basename"] != "noarch/" + identity["filename"] or record["version"] != identity["version"]
            or record["attrs"]["build"] != identity["build"] or record["attrs"]["subdir"] != "noarch"
            or "main" not in record["labels"] or record["sha256"] != identity["conda_sha256"]):
        raise ValueError("Conflict with an existing Anaconda.org distribution")
    with urlopen(f"https://api.anaconda.org/download/{dist}", timeout=120) as response:
        digest = hashlib.file_digest(response, "sha256").hexdigest()
    if digest != identity["conda_sha256"]:
        raise ValueError("Anaconda.org serves different package bytes")
    return True


def publish_conda(directory):
    data = metadata(directory)
    if not channel_matches(data):
        subprocess.run(["anaconda", "upload", "--user", ORG, "--register", "--label", "main",
                        "--no-progress", "--fail", str(directory / data["filename"])], check=True)
        if not channel_matches(data):
            raise ValueError("Uploaded package missing from Anaconda.org")


def publish_notes(directory):
    data = metadata(directory)
    tag = data["tag"]
    source = data["source"]
    repo = os.environ["GITHUB_REPOSITORY"]
    notes = f"""Source commit `{source}`. Package version `{data['version']}`, build `{data['build']}`.
Conda file `{data['filename']}` has SHA-256 `{data['conda_sha256']}`.
Image fingerprint `{data['fingerprint']}`.
Registry image `{data['image_ref']}`.
SIF SHA-256 `{data['sif_sha256']}`.

Install on x86-64 Linux. gwflow pulls the packaged image automatically when the cache is cold.

```bash
conda create -n mapping-{data['version']} --override-channels -c MOMA-AUH -c gwforg -c conda-forge \\
  python=3.12 gwflow={MIN_GWFLOW} MOMA-AUH::{PACKAGE}={data['version']}={data['build']}
```

If the default image cache is not shared, set `GWFLOW_IMAGE_CACHE` to a directory at the same path on the frontend and all workers. For a private image, configure Apptainer credentials on the frontend before the first pull.

[Default-branch CI](https://github.com/{repo}/actions/runs/{os.environ['SOURCE_CI']})

[Installed-package test evidence](https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']})
"""
    old = api("releases/tags/" + quote(tag, safe=""), missing=True)
    if old is not None:
        if (old["tag_name"] != tag or old["name"] != tag or old["target_commitish"] != source
                or old["draft"] or old["body"].replace("\r\n", "\n").rstrip() != notes.rstrip()):
            raise ValueError("Conflict with the existing GitHub release")
        return
    subprocess.run(["gh", "release", "create", tag, "--verify-tag", "--target", source, "--title", tag,
                    "--notes-file", "-", "--repo", repo], input=notes, text=True, check=True)


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "guard":
        guard()
    elif action == "reuse-pr-ci":
        reuse_pr_ci()
    elif action == "saved":
        saved_artifact(*args)
    elif action == "versions":
        versions()
    else:
        directory, = map(Path, args)
        if action in {"record", "verify"}:
            metadata(directory, save=action == "record")
        elif action == "publish-conda":
            publish_conda(directory)
        elif action == "publish-notes":
            publish_notes(directory)
        else:
            sys.exit(f"Unknown action {action}")
