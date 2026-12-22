# Shared agent sessions in the chat

Date: 2026-12-22. Status: draft, waiting for approval.

## Intent

The person develops with several agents and models (Claude Code, Codex, others) and wants to work from the Allmachine chat without being tied to one vendor's app or losing what those apps can do. In their words, they do not want to "go back and forth to the apps and chat and explain what i did where when the chat fails me and i need to use the app again".

The rule every decision follows: **moving between the chat and an agent's app, or from one agent to another, never requires explaining anything again.**

They said they do not know fully how the chat should function, so the behaviour below is a proposal. The approach, one shared session, is their choice.

## Goals

- An agent mentioned in a group continues one ongoing session for that group instead of starting from nothing.
- That same session opens in the agent's own app or terminal interface, with everything the app offers.
- Work done in the app becomes known in the group without the person writing it down.
- Another agent mentioned next knows what was said and done since its own last turn.
- Any agent with a command line still takes part. Two models of one vendor are two names, such as `claude -p --model opus` and `claude -p --model sonnet`.

## Non-goals

- Rebuilding the agents' apps in the chat: no live output, approvals or diff views.
- Moving a session between computers. It lives where its responder runs.
- Bringing a session that was started in an app into the chat. A possible later addition.
- Using the chat and the app on one session at the same moment.

It has failed, even if it technically works, if the person has to track which side is current, if a session silently loses turns, or if an agent outside Claude Code and Codex stops working.

## How it works today

- A responder (`chat_respond` in `allmachine/worker.py`) runs its command once per mention, with that one message as the prompt, and posts what it prints. Runs happen one after another.
- In a cloud desktop, `deploy/container/chat_responders.py` keeps the responders from the desktop's settings running. On a registered computer a person starts one by hand.
- `allmachine/chat.py` stores groups and messages. It does not know which responders exist or what they are doing.

## Approaches considered

1. **One shared session per agent and group (chosen by the person).** Switching becomes harmless, and it uses features the agents already have. Live steering stays in the app, and one side is used at a time.
2. **The agent's terminal interface inside the chat page.** Keeps all terminal features, but is poor on a phone, excludes the desktop apps, and other agents still cannot see what happened.
3. **The chat as a full agent app.** Nicest when complete, by far the most work, and always behind the real apps, so switching remains.

## What was tested

On this server, with Claude Code 2.1.352 and Codex CLI 0.178.0:

| Check | Claude Code | Codex |
|---|---|---|
| Continue a session by ID from the command line, same ID | works | works |
| A turn in its own interface lands in the same session file | works | works |
| Back on the command line, that turn is known | works | works |
| Open it in the desktop app by ID | `xdg-open "claude://resume?session=ID&cwd=FOLDER"` works, all turns shown. `claude --desktop` refuses without a terminal | `xdg-open codex://threads/ID` works, all turns shown |
| Open it a second time | goes to the same session, no copy, but does not load newer turns | same session |
| The chat adds a turn while the app has it open | runs, but the app does not see it, and the next turn in the app leaves it out | refused: "already has an active writer", also while the app is idle |
| Another way in while the app has it open | none found | `codex queue --thread ID --message TEXT` runs it in the open app, visible there; the answer is `last_agent_message` of `task_complete` |
| A copy for a note while the app has it open | works | works |

A responder in a cloud desktop has no `DISPLAY`; with `DISPLAY=:20` both links work.

Tested on 2026-12-22 in the cloud desktop `main`, with Claude Desktop 19.39161 and Codex's app 26.1215.

## What the person sees

```
website                         claude · idle      [Open session] [New session]
                                codex  · working   [Open session] [New session]
-------------------------------------------------------------------------------
owner    @claude make the header sticky
claude   Done, but it overlaps the menu on mobile.
             (opens the session, works in Claude Code)
claude   Worked in the app: fixed the overlap with a smaller offset below
         600 px. Changed header.css and menu.js. The tests pass.
owner    @codex review that
codex    Looks right. One case is missing: ...
```

- **Agent line.** Each responder serving the group shows its name, where it runs and its state: idle, working, in use in the app, or offline.
- **Open session** opens the agent's app at this session on the computer where the responder runs, and takes the browser to that cloud desktop, or to that computer's remote desktop. Where that is not possible (headless, Windows for now, no app installed, no access to that screen), it shows the command to run there: `allmachine chat open NAME GROUP`, which opens the agent's terminal interface.
- The app or terminal interface opens with **its own normal permissions**, not the responder's. A responder is often allowed more because nobody is there to ask; in the app the person is. The model is carried over where the app allows it, and the guide says what is not.
- **New session** makes the next mention start a fresh session, after a confirmation. The old one stays in the agent's own history. A fresh session still receives the group's recent messages.

## Behaviour

### Which commands share a session

The responder recognises the command itself, so existing settings keep working without a change:

- `claude` with `-p` or `--print`: Claude Code.
- `codex exec`: Codex.
- Anything else, and a command that already chooses its session (`--resume`, `--continue`, `resume`, `--no-session-persistence`, `--ephemeral`): run per mention as today, but with the recent messages described below. It has no Open session or New session.

Each kind is a small adapter that answers: how to start, how to continue by ID, how to read the ID and answer from the output, how to tell that the session was used elsewhere, how to make a note from a copy, and how to open it. A further agent is one more adapter. The person's own flags (model, permissions, sandbox) are kept on every turn, including continued ones. A flag that cannot be kept must fail visibly, never fall back to wider permissions.

### Sessions

- One session per responder name and group, in the folder the responder uses for that group today.
- The computer running the responder keeps the record: agent kind, session ID, folder, the last chat message the agent was given, and the session's state after its last chat turn. It is kept under the state folder, readable by its user only, and survives restarts. The session ID never goes to the server.
- If the session is gone or its folder changed, a new one starts with the recent messages, and the answer says so in one line.

### What an agent is given

- On a mention: everything written in the group since the last message it was given, oldest first and with authors, followed by the mention as the request. Its own answers are left out because the session has them. App notes from other agents are included.
- A first turn, or an agent without a session, gets the newest messages, including its own.
- At most the newest 30 messages and 12,000 characters. If something was left out, the prompt says so and names `allmachine chat read`.
- Who may trigger a run does not change. But messages by participants who may not trigger one now reach the agent as background. The prompt keeps them apart, says they are what others wrote and not requests, and names the mention as the only request.

### Work done in the app

- The responder notices that a session was used when its stored file changed while no chat turn was running.
- When it has been quiet for two minutes, or at once if someone mentions any agent on that computer in that group and the session is not in the middle of a turn, the responder has the agent write a note of at most 100 words: what was done, what was decided, what is open. It is posted under the agent's name, starting with "Worked in the app:".
- The note is made from a **copy** of the session (`--fork-session`, `codex exec fork`), without the ability to change anything, so the session itself gains no turn and an app that still has it open is not disturbed. For Claude Code that means no tools; for Codex, which has no such switch, a read-only sandbox without network or approvals. An agent that cannot be held to this gets the plain line below. Copies must not pile up in the person's history.
- A note is a model run and counts toward the responder's hourly limit. If the limit is reached or the note fails, the group gets a plain "Worked in the app; no summary could be made."
- A note is visible to everyone who can read the group. A responder can be set not to post notes, in the desktop's responder settings or with an option of the command. They are on by default.

### One side at a time

- A mention that arrives while the session is in the middle of a turn in the app waits, and the agent line says "in use in the app". After ten minutes the responder posts that it did not run and asks to be mentioned again.
- An app left open but idle may not show turns the chat added. Open session is the way back in, and the guide says so. If the first tests show that typing into such an old view loses chat turns, the responder must detect it. The app's version then stays the group's session, since it holds the person's latest work, and the next mention gives the agent the chat messages it lost, its own answers included. The group is told in one line; the person has nothing to repeat.

### One name, one agent

Added on 2026-12-22 at the person's request. Two responders of one name in one group would both run for every mention, possibly in the same folder.

- Saving a desktop's responders is refused when an enabled one has a name that an enabled responder of another desktop already uses in a common group. No groups means all groups, and names are compared without regard to case, as mentions are. The message names the other desktop. The check runs only when the responders change, so an existing clash does not block other settings.
- Responders started by hand on a computer are not in any settings. When two running responders share a name in a group, the chat page says so and names both places. Both still answer: neither is silently switched off.

### A session that is open in Codex's app

Codex refuses a chat turn while its app has the session open, even an idle one. Decided by the person on 2026-12-22: the mention is then handed to the open app.

- It runs there, visible in the app, with **the permissions set in that app session**, not the responder's. The guide says so. Who may trigger it stays the same.
- The answer is read from the session file and posted like any other. Such a turn is the chat's own, not app use.
- If the app does not take the message within a minute, it is withdrawn, and the mention waits as for a session in use. It must never run later, unasked.
- A turn that waits for an approval in the app goes on waiting there. When the run's time is over, the group is told that the answer is in the app.

Claude Desktop does not see turns the chat adds while it has the session open. There the two sides part, and the agent gets the lost messages at the next mention, as described above.

### Server and permissions

- A responder reports its name, group, agent kind and state about every 10 seconds, also while a run is in progress. The server keeps this in memory only, ties it to the origin it established itself, and treats it as offline after 30 seconds. The reply carries waiting requests: open, or new session.
- A request names a responder and a group, never a command, path or session ID. The responder acts only on sessions it has recorded.
- **Open session** needs chat access and access to that desktop or that computer's remote desktop. **New session** needs chat access. Both are asked for through a dashboard session, never over the desktop tool or a computer's key. A cloud desktop at the Development control level has such a session and may use both: that level is meant to go beyond the ordinary limits (decided by the person on 2026-12-22).
- A request is dropped if the responder does not fetch it within 30 seconds, and the page says so.
- No cloud desktop gains the ability to set responders, and nothing changes in the control levels.

### Compatibility

- Requests and fields are only added, so `PROTOCOL` stays at 1. An older client's responder keeps working as today, without an agent line.
- It is a new feature: the server becomes 0.29.0 and the client 0.19.0. A cloud desktop has to be recreated once to get it.

## Verification

- Unit tests with stand-in agent commands: starting, continuing, a lost session, flags kept, what is given and its limits, notes, waiting, New session, and plain commands as today.
- Server tests: only a person can ask to open or start over, access is checked, reports expire, and an origin cannot report for another.
- By hand in a test desktop with real Claude Code and Codex: chat, app, chat; then the other agent; then a restart of the responder in between.
- The guide's chat section and its pictures are updated, and the project's usual checks pass.

## Settled while writing

These are the writer's calls, not the person's, and open to correction: notes are on by default and visible to the group; the app opens with its own permissions; the app's version wins if the two sides ever part; the limits of 30 messages, two minutes and ten minutes; a session started or cleared inside the app does not replace the group's recorded session; New session during a run applies after that run.

## Left to the builder

- How several responders on one computer coordinate, so that a mention of one waits briefly for another's note.

- How adapters and records are structured in the code, provided the command stays one implementation shared by the desktop tool and the clients.
- How each agent's stored session is read to tell quiet from mid-turn. Where that cannot be told, a minute without change counts as quiet.
- The exact words of prompts, and the look of the agent line within the page's present style.
