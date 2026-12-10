# Qualify and publish a mapping release

The source version identifies a local development build. A maintainer chooses the next release version and tag. The release workflow starts when GitHub receives a protected version tag.

## Prepare access

Enable Actions for the repository. Keep the default workflow token read-only. Protect the default branch and require the GitHub Actions check named `mapping-ci`. Apply the update and deletion rules to `v*` tags. Grant tag creation only to authorized maintainers through the organization's release process.

Give GitHub Actions in this repository access to the GHCR package `gwflow-dna-read-alignment` in the MOMA-AUH organization. The image upload job requests `packages: write`. The image lookup and installation checks request `packages: read`. Keep the `build-<fingerprint>` tags and their manifests while any supported Conda build references their digests. If you make the image public later, test an anonymous digest pull at that time.

Create the GitHub environment `anaconda-release`. Limit its deployments to protected release tags. Store a scoped `ANACONDA_API_TOKEN` in that environment. Give the token upload access for the mapping package in the MOMA-AUH Anaconda.org channel. Only the Conda upload job uses it. The release notes job requests `contents: write`.

The hosted Ubuntu jobs install native x86-64 Apptainer. They need access to GitHub, GHCR, Docker Hub, and the Conda channels. They use synthetic reads and references. Each worker process uses a SIF file staged on its host.

## Qualify the source

1. Set the intended version in `pyproject.toml`. Check the Conda build number and string in `conda-recipe/meta.yaml`.
2. Leave `src/gwflow_dna_read_alignment/image-manifest.json` equal to `{}`.
3. Merge the reviewed change through the protected default branch.
4. Wait for the default-branch push run of `ci.yml` to complete successfully.
5. When authorized to publish, tag that commit with `v` followed by the exact package version.

CI builds the locked SIF and a noarch Conda package. It runs both installed test suites in a fresh environment for each selected gwflow version. The list of versions contains 1.1.0 and the latest stable 1.x in the channel, once each.

After a merge, the push run can reuse a successful pull request run. It compares Git tree hashes, which identify the files and paths in each checkout. If the hashes match and the test evidence is available, the push run links to the pull request run in its summary. Otherwise, it runs the full qualification. The release guard still requires a successful `mapping-ci` check on the default-branch push run for the tagged commit.

## Follow the publication

The workflow serializes releases and allows the active release to finish. GitHub queues up to 100 pending releases in this group. [GitHub concurrency documentation](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)

The build fingerprint includes the pinned base, platform, image definition, copied files, explicit lock, build options, and image tools. The fingerprint stays the same when only the package version changes. A registry lookup must return a specific missing-manifest or missing-name response before the workflow builds. If the registry has the image, the workflow pulls it by digest. In both cases, Apptainer runs the image tests and compares the embedded lock.

The image upload job checks the fingerprint tag again. It publishes the tested SIF through Apptainer ORAS transport on a miss. It pulls the registry digest into a new file, compares the SIF checksum, and tests the pulled file. For a public package, it repeats retrieval with anonymous credentials and an empty cache. The manifest digest identifies the registry object. The SIF SHA-256 identifies the local file. [Apptainer registry guide](https://apptainer.org/docs/user/latest/registry.html)

The package build copies the working sources, injects `alignment.registry_ref` and `alignment.sif_sha256` into the copy, and disables Conda's automatic upload. The workflow saves the Conda file, `release.json`, and `SHA256SUMS` before testing. The qualification job installs the saved artifact and runs both test suites. The integration fixture starts with an empty gwflow image cache and checks that the automatically pulled SIF matches the released checksum.

The upload job compares any existing Anaconda.org distribution with the saved checksum and file contents. A fresh channel environment then installs the exact version and build using a new package cache. The channel test checks the downloaded bytes, installed Conda record, embedded image manifest, and full fixture. Each test job saves the environment lock, unit log, and fixture evidence with its run attempt. The release notes contain the tested installation command.

## Resume a run

Open the existing tagged run. Inspect the failed job and its logs. Correct the transient credential, registry, channel-indexing, or runner issue. Rerun the failed jobs in the same run. Request a rerun only when authorized to execute the workflow.

A complete rerun also checks for the original `sif-candidate` and `release-package` artifacts by run ID. It verifies saved checksums and source identities. The workflow reuses any matching remote SIF, Conda distribution, or release. A conflict stops publication. Investigate it before deciding on a new release identity. Keep saved artifacts available through the retry period.

## Use a released build

Use the exact channel, version, build, and gwflow version in the GitHub release notes. The installed package supplies its digest-pinned ORAS reference to gwflow. The frontend needs registry access on the first pull. If the image is private, configure Apptainer credentials on the frontend. Set `GWFLOW_IMAGE_CACHE` if the default cache path is not shared with the workers. Follow the [job preview steps](../README.md#size-and-preview-jobs).
