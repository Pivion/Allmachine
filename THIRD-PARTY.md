# Third-party software

Allmachine is copyright © 2026 Klaudijus Petrošius and licensed under the [GNU Affero General Public License, version 3](LICENSE). It builds on other people's work, which stays under its own licences. This file lists what an Allmachine image contains or downloads, so that anyone redistributing an image knows what they are passing on.

Licences marked *per upstream* are as the project states them; the others were read from the licence text or package metadata that ships with the component. Check the upstream project before relying on any of them.

## In every server image

| Component | Use | Licence |
| --- | --- | --- |
| [Selkies desktop image](https://github.com/selkies-project/selkies) | Base image: the Linux desktop and its browser streaming, without the programs named below | MPL 2.0 (*per upstream*, from the project's `LICENSE` file). The image also contains software from many other projects under their own licences |
| [Mozilla Firefox](https://www.mozilla.org/firefox/) | Web browser, Mozilla's own unmodified package | MPL 2.0 |
| [Ubuntu](https://ubuntu.com/legal/open-source-licences) packages | Operating system and desktop applications | Various free software licences, in `/usr/share/doc/*/copyright` |
| [noVNC](https://github.com/novnc/noVNC) 1.7.0 | Viewer for a registered PC's screen | MPL 2.0 for the core library; its HTML, CSS and images under BSD and other permissive licences. Full text in `/opt/allmachine/novnc/LICENSE.txt` |
| [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0 and its fit add-on | Browser terminal | MIT. Texts in `/opt/allmachine/xterm/` |
| [Starlette](https://github.com/Kludex/starlette), [Uvicorn](https://github.com/Kludex/uvicorn), [websockets](https://github.com/python-websockets/websockets) | Web server | BSD 3-Clause |
| [aiohttp](https://github.com/aio-libs/aiohttp) | HTTP client | Apache 2.0 and MIT |
| [Paramiko](https://github.com/paramiko/paramiko) | SFTP for shared folders | LGPL 2.1 |
| [cryptography](https://github.com/pyca/cryptography) | Release signatures, and Paramiko's dependency | Apache 2.0 or BSD 3-Clause |
| The Python packages those depend on | Installed with them | Various permissive licences (MIT, BSD, Apache 2.0); each package's own notice is in `/opt/allmachine/venv/lib/python3*/site-packages/*.dist-info` |
| Modified [TigerVNC](https://github.com/TigerVNC/tigervnc) 1.16.2 (`w0vncserver`) | Wayland screen sharing; the server passes it to clients that need it | GPL 2.0 or later. The binary, its full source, Allmachine's patch (`cosmic.patch`), the build script and the licence text are together in `/opt/allmachine/wayland-helper.zip` |
| [MinGW-w64](https://www.mingw-w64.org/) runtime | Start-up code in the helper for administrator windows (`admin-input/setup.exe`) | Public domain and permissive licences (*per upstream*); parts from GCC under GPL 3.0 with the runtime library exception |
| Chromium seccomp profile from [Microsoft Playwright](https://github.com/microsoft/playwright) | `deploy/chromium-seccomp.json` | Apache 2.0, in [deploy/PLAYWRIGHT-LICENSE](deploy/PLAYWRIGHT-LICENSE) |

### Not under an open licence

Ubuntu counts these as not free. They are in the image because their terms allow passing them on:

| Component | Use | Terms |
| --- | --- | --- |
| [UnRAR](https://www.rarlab.com/rar_add.htm) | Opening `.rar` archives | Freeware. May be distributed, also inside other software. Its source may not be used to develop a RAR compatible archiver or to re-create the RAR compression algorithm, which is proprietary. Full text in `/usr/share/doc/unrar/copyright` |
| Intel video drivers (`intel-media-va-driver-non-free`, `i965-va-driver-shaders`) | Video encoding and decoding on Intel graphics | MIT and EPL 1.0, with small programs for the graphics chip that Intel provides without their source. Texts in `/usr/share/doc/*/copyright` |

`nvtop` (GPL 3.0) and `libnvidia-egl-gbm1` (MIT) are open themselves; Ubuntu lists them apart because they are of use with drivers that are not.

The Selkies image comes with Google Chrome, which is proprietary, and with the RAR archiver, whose licence forbids including it in other software. Allmachine's image is made without them: they are in none of its layers. Images up to server 0.40.1 still contained both.

## Installed into cloud desktops by choice

When an administrator chooses Google Chrome, Codex in ChatGPT, Claude Desktop, Hermes Desktop, Visual Studio Code or another catalog app for a cloud desktop, it is downloaded from its vendor into that desktop under the vendor's terms. Their versions change over time, and their terms decide whether a container with them installed may be passed on.

## On registered computers

The Linux client installs or uses these on the computer it runs on:

| Component | Use | Licence |
| --- | --- | --- |
| [PySide6](https://doc.qt.io/qtforpython-6/licenses.html) (Qt for Python) | The graphical client | LGPL 3.0 (*per upstream*) |
| [websockets](https://github.com/python-websockets/websockets) | Connections to the server | BSD 3-Clause |
| [Paramiko](https://github.com/paramiko/paramiko) and cryptography | Optional folder sharing | LGPL 2.1; Apache 2.0 or BSD 3-Clause |
| [TigerVNC](https://github.com/TigerVNC/tigervnc) | Optional screen sharing: the distribution's package, on Ubuntu-based Wayland the project's own 1.16.2 package, or on COSMIC the modified build the server provides | GPL 2.0 or later (*per upstream*) |
| [Terminado](https://github.com/jupyter/terminado) and Tornado | Optional remote terminal | BSD 2-Clause and Apache 2.0 (*per upstream*) |
| SSHFS and FUSE | Optional folder mounts | GPL 2.0 and LGPL 2.1 (*per upstream*) |

The Windows client uses the same Python packages, [pywinpty](https://github.com/andfoy/pywinpty) (MIT) for the terminal, and for folders [WinFsp](https://github.com/winfsp/winfsp) and [SSHFS-Win](https://github.com/winfsp/sshfs-win), which the client installs with `winget` after asking. Where a Windows runtime is published (`windows-runtime-<number>` releases), that one download, which the server image also contains to put together the Windows installer, redistributes Python (PSF licence) and the packages above unmodified, built with [PyInstaller](https://pyinstaller.org/) (GPL 2.0 with an exception that covers what it builds). Qt and PySide6 are in it as separate library files that can be replaced, and each package's licence file is inside the download.
