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

An installation accepts a manifest only if the signature matches one of the public keys in `UPDATE_KEYS` in `allmachine/release.py`, the image is `UPDATE_IMAGE` with a digest, the version is newer than the one running, and the channel in the manifest is the channel it follows. The download location and the registry are therefore not trusted: neither can substitute other code.

## Channels

| Channel | Branch | Version | Where the manifest lives |
| --- | --- | --- | --- |
| Stable | `stable` | `X.Y.Z` from `SERVER_VERSION` | The latest GitHub release, tagged `vX.Y.Z`. The image is also pushed as `:latest` |
| Edge | `edge` | `X.Y.Z-edge.N`, N being the workflow run number | The rolling GitHub release tagged `edge`. The image is also pushed as `:edge` |

An edge build sorts before the stable release it leads to, so `X.Y.Z` counts as newer than every `X.Y.Z-edge.N`. Channels do not cross: an installation follows only the channel chosen in **Server updates**, and an administrator switches there to leave edge.

## One-time setup

1. Create the signing key somewhere outside the repository:

   ```sh
   python deploy/release/release.py keygen ~/allmachine-release.key
   ```

2. Add the printed public key to `UPDATE_KEYS` in `allmachine/release.py` and release that change. Installations built before a key was listed cannot update themselves; they are updated from source once.
3. Store the private key (the contents of the file) as the repository secret `ALLMACHINE_RELEASE_KEY`. Keep an offline copy. Anyone holding it can publish code that every opted-in installation will run with access to its Docker host.
4. Make the `ghcr.io/pivion/allmachine` package public, or installations cannot pull it.

To replace a key, list the new public key beside the old one, publish a release signed with the old key, then remove the old key in a later release.

## Documentation review before a stable release

Publishing to stable stops unless the guides and their pictures were reviewed for the version being released. Edge has no documentation check at all: it publishes whatever is on the `edge` branch. `deploy/release/check_docs.py` does two things:

- **In the test suite and for stable:** every relative link in the top-level `*.md` files, `docs/` and `deploy/` leads to a file, every `#anchor` to a real heading, and every picture under `docs/` exists, has a description and is used by a guide.
- **For stable only (`--release`):** `docs/review.json` must name the server and client versions being released and the checksum of every picture. Bumping a version, changing a picture or adding one makes the record stale.

A program cannot tell whether a paragraph or a screenshot still matches the product, so the record is a statement that a person or an agent checked. Before a stable release:

1. Read `README.md`, `docs/usage.md`, `docs/development.md`, `deploy/README.md` and this guide against the running product. Fix names, steps and options that changed.
2. Open every picture in `docs/images/` beside the screen it shows. Retake any that shows an old layout, old wording or a control that moved. Use the demo or a test installation, never a screen with real names, addresses or projects.
3. Run `python deploy/release/check_docs.py --approve` and commit `docs/review.json` with the release.

Do not run `--approve` to get a release out. If the pictures are stale, the release waits or goes to edge.

## Publishing

- **Stable:** bump `SERVER_VERSION`, add the `SERVER_CHANGES` entry, do the documentation review above, merge into `stable`. The workflow refuses a version that is already published.
- **Edge:** merge into `edge`. Every push publishes a new build.

`.github/workflows/release.yml` builds the image, pushes it, signs the manifest and attaches both files to the release. To do it by hand:

```sh
docker build -t ghcr.io/pivion/allmachine:0.13.0 .
docker push ghcr.io/pivion/allmachine:0.13.0
python deploy/release/release.py manifest \
    --image "$(docker inspect --format '{{index .RepoDigests 0}}' ghcr.io/pivion/allmachine:0.13.0)" \
    --out out --key ~/allmachine-release.key
python deploy/release/release.py verify out
```

`verify` checks the signature and the contents the way an installation does. It does not compare versions: an installation also refuses a release that is not newer than the one running, one from another channel, and one older than its feed announced before.

The version in the manifest always comes from `SERVER_VERSION`, whatever the image tag says. A manual edge build adds `--edge N`.

## Limits

- Every installation runs the same image, so a published image fits all of them. A single-container installation takes it with `docker compose pull` followed by `docker compose up -d`, or with the dashboard's **Install** button where the host set `SELF_UPDATE=1`.
- In the two-service layout the image carries its own `compose.yaml`, which replaces the one in the release folder. A single-container installation's compose file is never touched. Host settings stay in `.env` and `compose.override.yaml`, which an update never changes. A release that needs a new host setting must work without it.
- A release that starts but misbehaves is not rolled back automatically. In the two-service layout the previous image stays tagged `allmachine:before-update-<version>` (with `-` written as `_`, for edge builds) and the files are in `before-update-<version>.<random>` in the release folder.
