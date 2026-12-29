# Publishing a server release

A published release is a prebuilt image plus a small signed manifest. An installation checks the manifest of its channel and shows what is new under **Server updates**. With `SELF_UPDATE=1` on the host, an administrator can install the image the manifest names, by digest, from there. Without it the installation is updated on the host.

## What gets published

| File | Content |
| --- | --- |
| `release.json` | Version, channel, the image as `ghcr.io/pivion/allmachine@sha256:<digest>` and the notes |
| `release.json.sig` | A 64-byte Ed25519 signature over the exact bytes of `release.json` |
| `release.txt` | The version alone. An installation reads this first |
| `release-<version>.json` and `.sig` | The same manifest and signature under a name that carries the version |

An installation from 0.15.0 on reads `release.txt` and then the two files named after that version. A download address that is halfway through a new release can then never hand out the manifest of one release beside the signature of another. Installations older than that read `release.json` and `release.json.sig`, which stay published for them.

An installation accepts a manifest only if the signature matches one of the public keys in `UPDATE_KEYS` in `allmachine/release.py`, the image is `UPDATE_IMAGE` with a digest, and the version is newer than the one running. The dashboard also offers only the channel it follows; the update container does not know that choice, and checks everything else again itself. The download location and the registry are therefore not trusted: neither can substitute other code.

## Channels

| Channel | Publishing branch | Version | Where the manifest lives |
| --- | --- | --- | --- |
| Stable | `stable` | `X.Y.Z` from `SERVER_VERSION` | The latest GitHub release, tagged `vX.Y.Z`. The image is also pushed as `:latest` |
| Edge | `edge-release` | `X.Y.Z-edge.N`, N being the workflow run number | The GitHub release tagged `edge`, replaced by each build. The image is also pushed as `:edge`. Every build also keeps a release of its own, tagged `vX.Y.Z-edge.N` |

An edge build sorts before the stable release it leads to, so `X.Y.Z` counts as newer than every `X.Y.Z-edge.N`. Channels do not cross: an installation follows only the channel chosen in **Server updates**, and an administrator switches there to leave edge.

What is deployed from a commit is not published and has no version: it shows the last one with a build number, `X.Y.Z build N`, and sorts after it. A server that runs a build of a version still on its way to stable is not offered that version when it is out. Deploy it there, or let the server wait for the next one.

## From edge to stable

| Step | What it needs |
| --- | --- |
| **Source push** to `edge-source` | Keep adding pending notes. No workflow runs and no version changes. |
| **Edge release** from `edge-release` | One new server version for the batch, a new client version if needed, and passing checks |
| **Release candidate:** an edge build titled "Release candidate X.Y.Z-edge.N" | Also the documentation review and the security review below, recorded for exactly this code |
| **Stable release:** push the same commit to `stable` | A published release candidate made from this commit |

The workflow decides itself whether an edge build is a candidate, and its log says what is missing. A candidate updates the edge channel like any other build. Its version keeps the form `X.Y.Z-edge.N`, because installations accept no other. When something is found in a candidate, fix it, have the change reviewed, and publish the next one.

## One-time setup

1. Create the signing key somewhere outside the repository:

   ```sh
   python deploy/release/release.py keygen ~/allmachine-release.key
   ```

2. Add the printed public key to `UPDATE_KEYS` in `allmachine/release.py` and release that change. Installations built before a key was listed cannot update themselves; they are updated from source once.
3. Store the private key (the contents of the file) as the repository secret `ALLMACHINE_RELEASE_KEY`. Keep an offline copy. Anyone holding it can publish code that every opted-in installation will run with access to its Docker host.
4. Make the `ghcr.io/pivion/allmachine` package public, or installations cannot pull it.

To replace a key, list the new public key beside the old one, publish a release signed with the old key, then remove the old key in a later release.

## Documentation review of a release candidate

An edge build is a release candidate only if the guides and their pictures were reviewed for its version. Other edge builds are published without it. `deploy/release/check_docs.py` does two things:

- **On every run of the tests:** every relative link in the top-level `*.md` files, `docs/` and `deploy/` leads to a file, every `#anchor` to a real heading, and every picture under `docs/` exists, has a description and is used by a guide.
- **For a candidate (`--release`):** `docs/review.json` must name the server and client versions being released and the checksum of every picture. Bumping a version, changing a picture or adding one makes the record stale.

A program cannot tell whether a paragraph or a screenshot still matches the product, so the record is a statement that a person or an agent checked. For a candidate:

1. Read `README.md`, `docs/usage.md`, `docs/development.md`, `deploy/README.md` and this guide against the running product. Fix names, steps and options that changed.
2. Open every picture in `docs/images/` beside the screen it shows. Retake any that shows an old layout, old wording or a control that moved. Use the demo or a test installation, never a screen with real names, addresses or projects.
3. Run `python deploy/release/check_docs.py --approve` and commit `docs/review.json`.

Do not run `--approve` to get a release out. If the pictures are stale, publish an ordinary edge build and let stable wait.

## Security review of a release candidate

A candidate also needs a security review of its code. `deploy/release/check_security.py --release` compares the code with `deploy/release/security.json`, which holds the versions and a checksum of every file that is shipped or that publishes a release. Any change to them after the review makes it stale. An edge build that is no candidate may not have been reviewed yet.

The record is a statement that a person or an agent did the review. Do it like this:

1. **See what is new.** `python deploy/release/check_security.py` lists the files that changed since the last review, and `git diff vX.Y.Z` with the last stable version shows how.
2. **Have it read by someone who did not write it:** another person, or an agent started fresh for it, with [SECURITY.md](../../SECURITY.md) at hand. Go through these areas:
   - **The dashboard:** roles, sessions, tickets and addresses, which steps ask for a password, and text from others that ends up in a page.
   - **Registered computers:** what a computer's key opens, also a temporary, revoked or expired one or one in the hands of a changed client; what the owner has to allow; folder sharing; installers and client updates.
   - **Containers and code nobody reviewed:** what reaches the manager and its Docker socket, cloud apps, control levels, Proxmox, server updates and the release workflow.
3. **Hold every promise in SECURITY.md against the code**, and look for what a new feature should promise there. For each new way in, ask who can use it, what they need for it and where the server checks that. A check that only our own client makes is not a check.
4. **Look up the dependencies:** `pip-audit -r requirements.txt`, and whether the base image in the `Dockerfile` has a newer build.
5. **Confirm each finding in the code or with a test, then fix it**, with a test that fails without the fix. What is left open on purpose goes into SECURITY.md, under what is by design or as a known limitation. A way around one of its promises is never left open in a candidate.
6. **Review the fixes too**, then run `python deploy/release/check_security.py --approve` and commit `deploy/release/security.json`.

Do not run `--approve` to get a release out. A vulnerability that is already in a published version is fixed on edge as well, and named in the `SERVER_CHANGES` entry with **Security:** in front.

## Publishing

### Push source

Use `git push origin HEAD:refs/heads/edge-source` for ordinary work. The `edge` tag is something else: installations follow it. Add notes to `SERVER_NEXT` in `allmachine/release.py` and, for client changes, `NEXT` in `allmachine/updates.py`. Leave the version numbers alone. These pushes leave the published tag, image and update feed unchanged.

### Publish an edge release

Start from the latest source on `edge-source`. Prepare once for all pending changes. This example includes a server feature and a client fix.

```sh
last=$(gh release view --json tagName --jq .tagName)
git fetch origin "refs/tags/$last:refs/tags/$last"
python deploy/release/release.py prepare --since "$last" --server feature --client fix
python deploy/release/release.py notes --since "$last"
git add allmachine/release.py allmachine/updates.py
git commit -m "Prepare the next edge release"
```

Choose `feature` if the batch adds a feature, otherwise `fix`. Choose separately for the client and omit `--client` if it has no pending changes. Each edge release gets a new server version even when stable has not moved. For example, two successive fixes after 0.52.0 give 0.52.1 then 0.52.2. The release page lists all changes since the last stable tag.

For a **release candidate**, complete both reviews on that version and commit the records before publishing. Run the tests on Python 3.12. Push the prepared commit to both branches in one operation so that if either branch rejects the push, neither moves.

```sh
git push --atomic origin HEAD:refs/heads/edge-source HEAD:refs/heads/edge-release
```

Only `edge-release` starts the edge workflow. Pending notes or a version already published on either channel stop the build before the image is pushed. If a run fails, retry that run on the same commit before publishing another version.

### Promote a candidate

Wait for the published release candidate. Push its exact commit to `stable` without preparing another version. The repository opens on `stable`, so this also updates the source that visitors see.

### Manual publishing

`.github/workflows/release.yml` builds the image, pushes it, signs the manifest and attaches the files to the release. The release page gets the change log of the server and the client since the last stable release, on both channels (`release.py notes --since vX.Y.Z`). The dashboard's **Server updates** shows the newest version's changes and links there. To do it by hand:

```sh
docker build -t ghcr.io/pivion/allmachine:X.Y.Z .
docker push ghcr.io/pivion/allmachine:X.Y.Z
python deploy/release/release.py manifest \
    --image "$(docker inspect --format '{{index .RepoDigests 0}}' ghcr.io/pivion/allmachine:X.Y.Z)" \
    --out out --key ~/allmachine-release.key
python deploy/release/release.py verify out
```

Then push the image as `:latest` too, and create the GitHub release `vX.Y.Z` with every file in `out`.

`verify` checks the signature and the contents the way an installation does. It does not compare versions: an installation also refuses a release that is not newer than the one running, one from another channel, and one older than its feed announced before.

The version in the manifest always comes from `SERVER_VERSION`, whatever the image tag says. A manual edge build writes `X.Y.Z-edge.N` to `allmachine/BUILD` before `docker build`, so that the image knows it is one, and adds `--edge N` here.

## Limits

- Every installation runs the same image, so a published image fits all of them. A single-container installation takes it with `docker compose pull` followed by `docker compose up -d`, or with the dashboard's **Install** button where the host set `SELF_UPDATE=1`.
- In the two-service layout the image carries its own `compose.yaml`, which replaces the one in the release folder. A single-container installation's compose file is never touched. Host settings stay in `.env` and `compose.override.yaml`, which an update never changes. A release that needs a new host setting must work without it.
- A release that starts but misbehaves is not rolled back automatically. In the two-service layout the previous image stays tagged `allmachine:before-update-<version>` (with `-` written as `_`, for edge builds) and the files are in `before-update-<version>.<random>` in the release folder. In the single-container layout the image is kept under the same kind of name, and the compose files and the database are in `backups/before-update-<version>.<random>` in the data folder.
