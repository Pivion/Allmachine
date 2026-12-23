# Contributing

Thank you for looking. Allmachine is a small project with one maintainer, so the most useful contributions are the ones that are easy to check.

## Before you write code

- **Bugs:** open an issue with the version, how you installed it and the steps that show the problem.
- **Security problems:** do not open an issue. See [SECURITY.md](SECURITY.md).
- **Features:** open an issue first and describe what you want to do with it. Allmachine is for one person or a small trusted group running their own server; changes that pull it towards multi-tenant hosting are unlikely to be accepted.

## Working on it

The [development guide](docs/development.md) has the layout of the code, the checks and the conventions. In short:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install 'PySide6-Essentials>=6.6,<7'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
./demo --port 8791
```

The demo runs the dashboard with sample data and no Docker. For anything that touches containers, use a test host and a container name other than your real installation's.

## What a change needs

- **Tests** for behaviour that can be tested without Docker. The suite must pass.
- **The guides updated** when behaviour or wording changes: `README.md`, `docs/usage.md`, `deploy/README.md`. `python deploy/release/check_docs.py` finds broken links and unused pictures.
- **A version bump and a change note** following the policy in [AGENTS.md](AGENTS.md): a feature raises the middle number, a fix the last. The server (`allmachine/release.py`) and the client (`allmachine/updates.py`) are versioned separately; bump the client only when the client package changes.
- **No weakening of the security rules** in AGENTS.md without saying so plainly in the pull request: what holds the Docker socket, what the manager accepts, what a cloud desktop can reach.
- **Plain wording** in anything a user reads. Say what a switch does and what it grants.

## Licence

Allmachine is licensed under the [GNU Affero General Public License, version 3](LICENSE). By contributing you agree that your contribution is licensed under the same terms. You keep the copyright in what you write.
