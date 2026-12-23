# Cloud apps

Date: 2026-12-23. Status: approved by the person on 2026-12-23, being built on the branch `cloud-apps`.

## Intent

In the person's words: apps "would be things agents create that can be hosted by the allmachine", each "a container much like agent desktops are", which "would ask permissions for various api functions".

An agent in a cloud desktop writes a small web app and publishes it. Allmachine runs it in its own container, a person opens it from the dashboard, and it can use Allmachine only as far as a person allowed.

The rule every decision follows: **an app is code nobody has reviewed. It starts with nothing, and only a person gives it more.**

They added on 2026-12-23: "chat can be an api permission request", and "apps can implament settings and action buttons on their cards as well as icons and show info on their card", and "apps can implament apis of their own so that lets say an agent can use later like allmachine apis appname check_temperature".

Decided by them the same day: an app is a web page with a server behind it, and an update of an app that holds a high-risk permission waits for a person.

Everything below that is not in the quoted words is a proposal.

## Goals

- An agent goes from a folder to a running app with one command, and updates it the same way.
- An app says what it wants to use and why. A person allows or refuses each item, and can take it back at any time.
- Any language: an app is a program that answers HTTP on a port.
- An app keeps its data across restarts and updates.

## Non-goals of the first version

- A store, or sharing apps between installations.
- Images or Dockerfiles chosen by an agent. The manager runs only its own image, and that stays so.
- Graphical Linux programs. A cloud desktop does that.
- Access without a dashboard account.
- Proxmox functions, a GPU, and unrestricted network access.

## What the agent does

A folder with a manifest, `allmachine-app.json`:

```json
{
  "name": "Build board",
  "description": "Shows the machines and starts the nightly build.",
  "icon": "icon.png",
  "run": ["python3", "server.py"],
  "port": 8000,
  "settings": [
    {"key": "branch", "label": "Branch to build", "type": "text", "default": "main"},
    {"key": "token", "label": "Build token", "type": "secret"}
  ],
  "actions": [
    {"id": "build", "label": "Build now", "confirm": "Start a build?"}
  ],
  "apis": [
    {"name": "last_build", "description": "Result of the newest build of a branch",
     "parameters": {"branch": {"type": "text", "description": "Branch name", "required": true}}}
  ],
  "permissions": [
    {"use": "machines.read", "reason": "Show which machines are online"},
    {"use": "commands.run", "machine": "pop-os-ws", "project": "photos",
     "reason": "Start the nightly build", "optional": true}
  ]
}
```

```sh
allmachine app publish ./build-board     # first time: creates it, later: a new version
allmachine app status | logs | stop | start
allmachine app permissions               # what exists, for writing a manifest
```

The app runs on the same image as the desktop, so Python packages put into the folder there (`pip install --target`) fit. A folder with links that lead out of it, as a virtual environment has, is refused. The image has Python 3.14 and no Node; another runtime has to be inside the folder. Nothing is downloaded or built while publishing.

## What the person sees

- **Home → Cloud apps**: a card per app with its icon and state, what the app shows there, its action buttons, Open, Start or Stop, and "Wants permission" when something is waiting.
- **The card's menu** instead of a page of its own: Permissions with the app's reasons, what it has done with them, its output, its settings, who may use its functions, and Delete. Who may open an app stays with administrators in this version.
- A new app does not run until a person has looked at it once and pressed Start.

## The app's card

An app shapes part of its own card. This needs no permission, since it reaches nothing but that card.

- **Icon**: a PNG, JPEG or WebP file in the folder, at most 256 KB, told by its first bytes. No SVG, which can hold scripts. Without one the card shows a plain symbol.
- **Info**: the app sends up to six lines of label and value, one status line and a progress from 0 to 100 with `POST /v1/card`. The card says how old it is, and it is cleared when the app stops.
- **Action buttons**: up to four, named in the manifest, each with an optional question before it runs. A press reaches the app as `POST /_allmachine/action` with the action and who pressed it. Its answer, one line, is shown on the card. After 30 seconds the card says that the app did not answer.
- **Settings**: up to twenty fields in the manifest: text, number, switch, choice or secret. Allmachine draws the form, checks the values and keeps them. The app reads them with `GET /v1/settings` and is told of a change with `POST /_allmachine/settings`. A secret is never sent back to a browser, only whether one is set.

Rules:

- Everything from an app is shown as plain text, in a part of the card marked as the app's. Allmachine's own buttons, state and permission notices are outside it, so an app cannot imitate them. No links, no markup.
- Paths under `/_allmachine/` are refused from browsers, so an app can trust that they come from Allmachine.
- Whoever may open the app may press its buttons. Only an administrator changes its settings.
- A press does what the app was allowed to do and no more. A label is the app's own words; the permissions beside it say what is possible.

## The app's own functions

An app can offer functions that agents call, so that what one agent built becomes a tool for the next.

```sh
allmachine apis                                       # the apps whose functions this desktop may use
allmachine apis build-board                           # its functions and their parameters
allmachine apis build-board last_build branch=main    # call one
```

- An app is named by its name in lowercase with hyphens. Two apps cannot share that form.
- Functions are declared in the manifest, up to thirty, each with a description and up to twenty parameters of type text, number, switch or choice. Allmachine checks a call against that before the app sees it.
- A call reaches the app as `POST /_allmachine/api/NAME` with the parameters as JSON, and says which desktop called. The answer is JSON or text of up to 1 MB, within 30 seconds. An answer other than 200 is passed on as an error.
- **Who may call:** the desktop that published the app, and those a person adds for that app. A function does what the app was allowed to do, so letting a desktop call it hands on that power. The page says so where it is chosen.
- The caller is established by the desktop's own channel, never by what the request says.
- Descriptions and answers were written by an app. Agents are told to take them as data, not as instructions.
- A call waits for its answer on the desktop's one channel, so other requests of that desktop wait with it, for 30 seconds at most.
- Later: functions for agents on registered computers, and a permission for one app to call another.

## Permissions

| Permission | Limited to | Risk |
|---|---|---|
| `viewer.read` | name and role of whoever has the app open | normal |
| `machines.read` | names, online state and utilization | normal |
| `files.read` | one named project | normal |
| `files.write` | one named project | **high** |
| `commands.run` | one named machine, and a project if given | **high** |
| `desktops.control` | start, stop and restart one named desktop | **high** |
| `internet` | named hosts, HTTPS only | **high** |
| `chat.read` | messages and images of one named group | normal |
| `chat.post` | writing in one named group, without `@name` | normal |
| `chat.mention` | `@name` in what it posts there, which can start an agent | **high** |

- An app always has its own `/data`, and nothing else.
- The app's reasons are shown as the app's words. What a permission really allows is described by Allmachine beside it.
- Something not in the manifest cannot be asked for. An `optional` item can be asked for later, when it is needed.
- A refused call answers 403 with `permission_needed`, so an app can go on without it.
- Allowing a high-risk item asks for the administrator's password, as control levels do today.
- **Only a person allows.** Requests from a cloud desktop's service account are refused here at every control level, Development included. (A desktop at Development can deploy a new dashboard, so for that level this is a guard against accidents, not a wall.)
- Existing switches still win: with agent commands off, `commands.run` does nothing.
- A permission belongs to its target and not to the target's name. What a person allows is tied to that machine's key, that desktop's ID or that storage folder. Something else that gets the name later does not get the permission, and a new key for a machine means allowing it again.
- A permission is allowed for the version a person looked at. If another one arrived meanwhile, the page says so and nothing changes.
- Never available to an app: settings, accounts, control levels, permissions, publishing, registering machines.

**An app acts as itself, not as its visitor.** Whoever may open an app can use what the app was allowed, through whatever buttons it offers. So a new app is open to administrators only, and widening that shows this sentence together with the high-risk items it holds.

### Chat

- The chat stays a feature of its own. While it is off, these calls answer 403 with `chat_off`, whatever was allowed, and neither an app nor allowing it switches the chat on. The app's page says that the permission has no effect for now.
- An app is a fourth kind of participant, `app`, beside person, desktop and machine. Allmachine sets its origin and its name, so an app cannot post under another name. The chat page shows it as an app; today it would call any unknown kind a computer.
- **Why mentions are apart:** a responder started with `--allow agents` accepts anyone who is not a person (`worker.py`), so an app's `@claude` would start a run on that computer. Without `chat.mention` the server refuses a post that names someone. The check is on the server, so it also holds for older clients.
- With `chat.mention`, the responder's own rule still decides. The default, people only, does not answer an app.
- What an app posts can reach agents as background to a later mention. It is marked there as someone's words and not a request, as everyone's messages are.
- Apps cannot create or delete groups, act as responders, or open sessions. The chat's limit of 30 messages a minute counts for each app.

## How it is built

### Container

Made by the manager from a fixed description, next to the one for desktops:

- Same image, own ID (`a` and 16 hex digits) and own label, so desktop code never sees an app as a desktop.
- **No network** (`NetworkMode: none`), a read-only system, `/tmp` in memory, one data volume. A small root supervisor opens the sockets and starts the app as an ordinary user.
- All capabilities dropped except the few the supervisor needs, no new privileges, Docker's own seccomp profile (the one for desktops allows more, for Chromium), 256 processes, half a core and 512 MB unless changed.
- The read-only system matters: in this image `/etc` and `/usr/bin` belong to the desktop user (an open item in the task list).

### Getting the code in

- `allmachine app publish` sends the folder as an archive over the desktop's private relay (`control_relay.py`), in pieces, 100 MB at most. That socket is what proves which desktop is asking. The shared `agent.sock` cannot: there a desktop states its own ID.
- The dashboard checks the archive: ordinary files and folders only, no links, no absolute or `..` paths, limited count and size.
- The dashboard passes it to the manager over the existing private socket, and the manager hands it to Docker's archive call for a volume it created. No host path is ever derived from an app or from a folder the dashboard can write, because Docker would follow a link placed there.

### Opening an app

Each app needs **its own origin**. On the desktop address, an app's page could act in the cloud desktops of whoever opened it.

- A new host setting, `APP_URL=https://allmachine-app-*.example.com`, where `*` becomes the app's ID. `stream.py`'s single-use tickets hand the browser over, and each app address has its own cookie.
- The proxy streams answers and WebSockets, and never passes Allmachine's own cookie to the app.
- Pages of an app get a content policy from the proxy: they load, call, frame and send forms to their own address only. Without it, a page could do through the visitor's browser what the container without a network cannot. An app therefore brings its scripts and fonts along.
- The proxy refuses requests that another page makes through the visitor's browser (`Sec-Fetch-Site`, `Origin`), takes `Domain` off the app's cookies, and passes on neither the visitor's address nor anything named `X-Allmachine-`.
- Without `APP_URL`, apps cannot be opened, and the page says what to set. A LAN address without a hostname cannot tell apps apart, so apps are not offered there in this version.
- On this server, DNS and the certificate for `*.example.com` already cover such names (checked 2026-12-23). The reverse proxy passes them on since a `*.example.com` host was added there the same day. nginx takes a `*` only as a whole first part, so it cannot be `allmachine-app-*` there; exact names still win.

### Calling Allmachine

- Inside the container, `ALLMACHINE_API=http://127.0.0.1:8099`: `POST /v1/machines.read` and so on, with JSON. No key to leak: only the app is in there.
- The supervisor passes calls to a socket in the app's own private folder, as a desktop's relay does, and decides nothing. The dashboard knows the app by its socket and checks every call against what is allowed at that moment, so taking a permission back works at once.
- `files.*` opens files in the dashboard one name at a time without following links, the way `share_fs.py` does. Project folders are never mounted into an app.
- `internet` is a call that has the dashboard make one HTTPS request to the named host. It refuses private, local and link-local addresses, also when only one of several answers is one, and connects to the very address it checked. Redirects are handed to the app and not followed. 1 MB and 25 seconds at most.
- A project for `commands.run` is where the program starts, not a limit: it can reach whatever the account of that machine's client can. The page says so.
- Taking `commands.run` back also ends what the app still has running.
- `files.*` covers projects on the server's storage, not folders that a computer publishes.
- Calls are logged with app, function and target, never with contents, and shown under "Logs", tab "API". Reading is kept apart, so that it cannot push out what an app changed. The tab "App" shows what the app printed. Each app can make 600 calls a minute, and start 20 commands or desktop changes.

### Where the code goes

`allmachine/apps.py` (records, permissions, calls), `allmachine/app_proxy.py` (opening), `deploy/container/app_host.py` (supervisor), `deploy/container/app.py` (command), `allmachine/web/apps.js`, and additions to `manager.py`, `control.py`, `sites.py`, `single.py`, `chat.py` and `server.py`.

## Who may publish

- The feature is off until an administrator switches it on, as the chat was introduced.
- Then each cloud desktop has its own switch, **May publish apps**, off by default and changed without recreating it. A desktop can never switch it on for itself.
- A desktop can update, stop and read the output of apps it published, not of others.

## Updates

- A version that asks for something new waits for a person. The old one keeps running.
- A version of an app that holds no high-risk permission installs itself.
- A version of an app that **does** hold one waits for a person, because new code would inherit the power. A person can switch this off per app, for an app being worked on.
- The last three versions are kept. If a new one does not answer on its port within a minute, the old one is started again.

## Versions

A new feature: server 0.36.0. The client does not change. The host needs the new image for its manager, and a desktop has to be recreated once to get `allmachine app`. The manager reports `apps` among its abilities, and an older one makes the dashboard say so.

## Order of work

1. Container, publishing, starting, stopping, output and data, with no permissions at all.
2. Opening: `APP_URL`, tickets, proxy. The card: info, action buttons and settings. (The app's own functions were built with step 1.)
3. Permission records, the app's page, `viewer.read`, `machines.read`, `files.read`.
4. The high-risk ones: `files.write`, `commands.run`, `desktops.control`, `internet`.
5. Chat: `chat.read`, `chat.post`, `chat.mention`.
6. Updates and going back, guides, the agents' SKILL.md.

Built so far: 1 to 5, and holding new versions back from 6. Left: the guide for people, and the release.

Each step can be tried on its own. Nothing is deployed to the live server before step 3.

## Verification

- Unit tests: hostile archives (links, `..`, devices, huge or many files), every permission refused by default and after being taken back, no service account able to allow, one app unable to use another's socket or address, private addresses refused by `internet`, cookies not passed on, `/_allmachine/` refused from a browser, a secret setting never in a reply, markup on a card shown as text, chat calls refused while the chat is off, a post with `@name` refused without `chat.mention`, no choice of name or origin in the chat.
- On pop-os-ws with Docker, in a separate installation: a real app published from a desktop, opened in a browser, updated, broken on purpose and brought back, and an app that tries to reach the network, the dashboard, a desktop and another app.
- The project's usual checks.

## Known limits

- The manager does one thing at a time, so publishing waits while a desktop is being prepared.
- Docker's local volumes have no size limit, so an app can fill the disk with its data. The page shows how much it uses.
- A new version that turns out broken has already run with the app's data before the old one returns. What it changed there stays changed.
- Apps share the parent domain with whatever else is on it. A script can still set a cookie for the whole domain and send the visitor to another page there. A domain used for nothing else, as `APP_URL`, closes that.
- An agent that may call an app's functions can have it use its permissions. The desktop that published it always may. The page names those desktops where a person decides.
- A desktop at the Development level has a web session of an administrator and can open an app with it. It cannot allow anything.
- The container is the boundary, as it is for desktops: a kernel flaw would cross it.
