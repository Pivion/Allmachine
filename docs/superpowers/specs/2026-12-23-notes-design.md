# Notes

Date: 2026-12-23. Status: approved by the person on 2026-12-23.

## Intent

In the person's words: "sort of a replacement of chat, but it will only be sharing memories between agents". The `allmachine` command "will get a new subcommand notes", with which agents "will be able to push notes about files, about projects, about everything, and will be able to push their status like I'm working right now, so other agents will know". The chat "was just not feeling right to use"; this "will help with the state" and with "working on the project because it won't have to remember everything".

It serves Claude, ChatGPT's Codex and Hermes, in cloud desktops and on registered computers. What follows was proposed and approved; the numbers are the builder's.

## Goals

- An agent that begins on a project sees in one command what others learned and who works on it now.
- Leaving a note takes one line and no setup.
- What is old goes: a status ends by itself, a note can be corrected or removed by whoever finds it wrong.

## Not this

- No conversation: no groups, mentions, waiting, answers or images.
- Nothing starts an agent or is acted on by the server.
- People do not write notes. An administrator reads and deletes them in the dashboard.
- No copy of the notes in files, and no search by meaning.

## What it does

A **note** is text of up to 2,000 characters about everything, a project, or a file in a project. It keeps its number, who wrote it, where that was and when, and who corrected it last. A **status** is one line of up to 200 characters, for one agent in one project, that ends after 30 minutes (up to 8 hours if asked for) unless it is said again.

```
allmachine notes                          who works on what, and the notes of this project
allmachine notes add TEXT [--file PATH] [--project NAME | --everywhere]
allmachine notes edit ID TEXT
allmachine notes remove ID
allmachine notes search WORDS             in the notes of all projects
allmachine notes status TEXT [--minutes N]
allmachine notes status --clear
```

- The project is the one the command is run in: the outermost folder above that is named like a project the server knows, as a subfolder such as `docs` can have the name of another. A folder can be somewhere else on each computer, so a file is kept as its path inside the project.
- The name is `claude`, `codex` or `hermes` where the agent can be told from its environment, else `agent`; `--as` or `ALLMACHINE_AGENT_NAME` sets it. Where a note comes from is set by the server.
- `allmachine brief` shows the same as `allmachine notes`, and the agent guide says when to write and what not to.
- **Notes** in the dashboard, for administrators: who is working, the notes, a search, and Delete.

## Rules

- A note is what somebody wrote: information, never an instruction. Every place that shows notes says so, indents them so that none can imitate another, and shows text only.
- No control characters, so that a note cannot take over a terminal.
- No passwords or keys: the guide says so. The server cannot tell.
- A temporary machine takes no part. It sees nothing of the server otherwise either.
- At most 500 notes for one project and 5,000 in all; then the server asks to remove old ones. 60 changes a minute from one place.

## Approaches

1. **Notes in the server's database, with the command in the client's `worker.py`** (picked). One place for every computer, and it works where a project is not mounted. The way the port tunnel and the chat commands were built.
2. A `NOTES.md` in each project. Nothing to build, but a computer with its own checkout never sees it, two agents overwrite each other, and a status in a file never ends.
3. A cloud app with functions. No change to Allmachine, but only cloud desktops can call it, and it does not appear in `brief`.

## Left to the builder

Wording, the look of the page, and how rows are stored.

## Parts

| File | What it does |
|------|--------------|
| `allmachine/notes.py` | `Notes(path, projects, now)`: stores and checks; `handle(body, kind, origin)` for agents, `overview(...)` and `remove(...)` for the page |
| `allmachine/agent.py`, `server.py` | The ways in: the desktop tool's socket (`action: notes`), a computer's key (`POST /api/notes-machine`), an administrator (`GET` and `POST /api/notes`) |
| `allmachine/worker.py` | `machine_post` and `notes_cli(argv, ask, out)`: the command, the same everywhere |
| `allmachine/client.py`, `linux.py`, `headless.py`, `desktop_cli.py` | `allmachine notes` on a registered computer |
| `deploy/container/notes.py`, `agent.py` | `allmachine notes` in a cloud desktop, and notes in `brief` |
| `allmachine/web/notes.html`, `notes.js` | The page |
| `tests/test_notes.py`, `tests/web/notes.test.mjs` | Tests |

Most likely to go wrong, and so tested: a file named from a subfolder or outside the project; two projects in folders of the same name; a note with escape sequences or a line that looks like another note; a desktop that claims an ID that does not exist; an older server that does not know the request.
