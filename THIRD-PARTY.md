# Third-party software

Allmachine is copyright © 2026 Klaudijus Petrošius and licensed under the [GNU Affero General Public License, version 3](LICENSE). It builds on other people's work, which stays under its own licences. This file lists what an Allmachine image contains or downloads, so that anyone redistributing an image knows what they are passing on.

Licences marked *per upstream* are as the project states them; the others were read from the licence text or package metadata that ships with the component. Check the upstream project before relying on any of them.

## In every server image

| Component | Use | Licence |
| --- | --- | --- |
| [Selkies desktop image](https://github.com/selkies-project/selkies) | Base image: the Linux desktop and its browser streaming | MPL 2.0 (*per upstream*, from the project's `LICENSE` file). The image also contains software from many other projects under their own licences |
| [Ubuntu](https://ubuntu.com/legal/open-source-licences) packages | Operating system and desktop applications | Various free software licences, in `/usr/share/doc/*/copyright` |
| [noVNC](https://github.com/novnc/noVNC) 1.7.0 | Viewer for a registered PC's screen | MPL 2.0 for the core library; its HTML, CSS and images under BSD and other permissive licences. Full text in `/opt/allmachine/novnc/LICENSE.txt` |
| [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0 and its fit add-on | Browser terminal | MIT. Texts in `/opt/allmachine/xterm/` |
| [Starlette](https://github.com/Kludex/starlette), [Uvicorn](https://github.com/Kludex/uvicorn), [websockets](https://github.com/python-websockets/websockets) | Web server | BSD 3-Clause |
| [aiohttp](https://github.com/aio-libs/aiohttp) | HTTP client | Apache 2.0 and MIT |
| [Paramiko](https://github.com/paramiko/paramiko) | SFTP for shared folders | LGPL 2.1 |
| [cryptography](https://github.com/pyca/cryptography) | Release signatures, and Paramiko's dependency | Apache 2.0 or BSD 3-Clause |
| Chromium seccomp profile from [Microsoft Playwright](https://github.com/microsoft/playwright) | `deploy/chromium-seccomp.json` | Apache 2.0, in [deploy/PLAYWRIGHT-LICENSE](deploy/PLAYWRIGHT-LICENSE) |

## Only in images built with the bundled profile

`DESKTOP_PROFILE=bundled` downloads vendor applications while the image is built: Codex in ChatGPT, Claude Desktop, and Hermes into the desktop's home. They are proprietary or separately licensed, their versions change between builds, and their terms decide whether a built image may be passed on. Published Allmachine images use the `clean` profile and contain none of them.

Applications an administrator adds from the catalog (Google Chrome, Visual Studio Code and others) are downloaded from their vendors into a running desktop under the vendors' terms.

## On registered computers

The Linux client installs or uses these on the computer it runs on:

| Component | Use | Licence |
| --- | --- | --- |
| [PySide6](https://doc.qt.io/qtforpython-6/licenses.html) (Qt for Python) | The graphical client | LGPL 3.0 (*per upstream*) |
| [TigerVNC](https://github.com/TigerVNC/tigervnc) | Optional screen sharing | GPL 2.0 or later (*per upstream*) |
| [Terminado](https://github.com/jupyter/terminado) and Tornado | Optional remote terminal | BSD 2-Clause and Apache 2.0 (*per upstream*) |
| SSHFS and FUSE | Optional folder mounts | GPL 2.0 and LGPL 2.1 (*per upstream*) |
