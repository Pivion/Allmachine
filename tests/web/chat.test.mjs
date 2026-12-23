import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

import {Element, page} from "./dom.mjs";

const settle = async () => {
  for (let turn = 0; turn < 3; turn++) await new Promise(resolve => setImmediate(resolve));
};
const agent = more => ({name: "claude", kind: "desktop", origin: "main", agent: "claude", state: "idle", session: true, app: true, missed: false, double: false, ...more});
const chat = responders => ({groups: [{name: "general", kind: "general", last: 0, messages: 0}, {name: "website", kind: "project", last: 0, messages: 0}], messages: [], last: 0, responders});

// The chat page with these agents in the open group, and what it asked the browser to do.
async function open(responders) {
  const web = page();
  web.opened = [];
  web.asked = [];
  // Focus moves as in a browser, so that a test can see where it went.
  Element.prototype.focus = function () { web.document.activeElement = this; };
  web.run("window").open = (...args) => { web.opened.push(args); return null; };
  web.run("window").confirm = question => { web.asked.push(question); return web.agrees; };
  web.agrees = true;
  web.reply(200, chat(responders));
  web.load("marked.js");
  web.load("chat.js");
  await settle();
  web.rows = () => web.$("#agentRows").children;
  web.button = (label, row = 0) => web.rows()[row].querySelectorAll("button").find(node => node.textContent === label);
  web.focused = () => web.document.activeElement;
  web.warned = () => web.$("#agentDoubles").children.map(node => node.textContent);
  web.note = () => web.$("#agentNote");
  web.posted = () => web.sent.filter(item => item.body).map(item => item.body);
  web.poll = async (list, group) => {
    web.reply(200, chat(list));
    if (group) web.run("choose")(group);
    else await web.run("refresh")();
    await settle();
  };
  return web;
}

test("each agent shows its name, place and state", async () => {
  const web = await open([
    agent({name: "away", state: "offline"}),
    agent({origin_name: "Studio"}),
    agent({name: "codex", kind: "machine", origin: "pc", origin_name: "Work PC", state: "working"}),
    agent({name: "helper", state: "waiting"}),
    agent({name: "next", state: "queued"}),
  ]);
  assert.equal(web.$("#chatAgents").hidden, false);
  const text = web.rows().map(row => row.textContent);
  assert.match(text[0], /claude.*cloud desktop Studio.*idle/);
  assert.match(text[1], /codex.*computer Work PC.*working/);
  assert.match(text[2], /helper.*in use in the app/);
  assert.match(text[3], /next.*waiting its turn/);
  // It can be opened and started over as an idle one.
  assert.equal(web.button("Open session", 3).disabled, false);
  assert.equal(web.button("New session", 3).disabled, false);
  // Those that are away come last, and quietly.
  assert.match(text[4], /away.*offline/);
  assert.match(web.rows()[4].className, /offline/);
  await web.poll([]);
  assert.equal(web.$("#chatAgents").hidden, true);
});

test("buttons are there only for a session", async () => {
  const web = await open([
    agent({name: "a", session: false}),
    agent({name: "b"}),
    agent({name: "c", state: "working"}),
    agent({name: "d", state: "waiting"}),
    agent({name: "e", state: "offline"}),
  ]);
  assert.equal(web.button("Open session", 0), undefined);
  assert.equal(web.button("New session", 0), undefined);
  const off = row => [web.button("Open session", row).disabled, web.button("New session", row).disabled];
  assert.deepEqual(off(1), [false, false]);
  // A new session can be asked for during a run.
  assert.deepEqual(off(2), [true, false]);
  assert.deepEqual(off(3), [false, false]);
  assert.deepEqual(off(4), [true, true]);
});

test("open goes to the desktop or shows the command", async () => {
  const web = await open([agent(), agent({name: "codex", kind: "machine", origin: "pc"})]);
  web.reply(200, {url: "/desktop/"});
  const clicked = web.button("Open session").click();
  // Nothing can be asked twice while the first request is under way.
  assert.equal(web.button("Open session", 1).disabled, true);
  assert.equal(web.button("New session").disabled, true);
  await clicked;
  assert.equal(web.button("Open session", 1).disabled, false);
  assert.deepEqual({...web.posted()[0]}, {op: "open", group: "general", name: "claude", kind: "desktop", origin: "main"});
  assert.deepEqual(web.opened, [["/desktop/", "_blank", "noopener"]]);
  assert.match(web.note().textContent, /Opening claude's session on cloud desktop main\. It appears there in a few seconds\./);
  // The browser may have held the window back, so the way is also a link.
  assert.equal(web.note().querySelector("a").href, "/desktop/");
  assert.equal(web.note().querySelector("a").textContent, "Go to cloud desktop main");
  // A refresh leaves what was said.
  await web.poll([agent()]);
  assert.match(web.note().textContent, /Opening claude's session/);

  await web.poll([agent(), agent({name: "codex", kind: "machine", origin: "pc"})]);
  web.reply(200, {command: "allmachine chat open codex general"});
  await web.button("Open session", 1).click();
  assert.equal(web.opened.length, 1);
  assert.match(web.note().textContent, /^Run this on computer pc:/);
  assert.equal(web.note().querySelector("code").textContent, "allmachine chat open codex general");
  // It stays until the group changes.
  await web.poll([], "general");
  assert.equal(web.note().querySelector("code").textContent, "allmachine chat open codex general");
  assert.equal(web.$("#chatAgents").hidden, false);
  await web.poll([], "website");
  assert.equal(web.note().textContent, "");
  assert.equal(web.$("#chatAgents").hidden, true);
});

test("an address outside this site is not opened, and a refusal is said", async () => {
  const web = await open([agent()]);
  for (const url of ["//evil.example/", "/\\evil.example/", "https://evil.example/", "javascript:alert(1)"]) {
    web.reply(200, {url});
    await web.button("Open session").click();
    assert.equal(web.note().querySelector("a"), null);
  }
  assert.deepEqual(web.opened, []);
  web.reply(409, {detail: "Wait for the answer first."});
  await web.button("Open session").click();
  assert.equal(web.note().textContent, "Wait for the answer first.");
  await web.poll([agent()]);
  assert.equal(web.note().textContent, "Wait for the answer first.");
  assert.equal(web.button("Open session").disabled, false);
});

test("new session asks first", async () => {
  const web = await open([agent()]);
  web.agrees = false;
  await web.button("New session").click();
  assert.deepEqual(web.asked, ["Start a new session for claude in general? The old one stays in the agent's own history."]);
  assert.deepEqual(web.posted(), []);
  web.agrees = true;
  web.reply(200, {});
  await web.button("New session").click();
  assert.deepEqual({...web.posted()[0]}, {op: "new", group: "general", name: "claude", kind: "desktop", origin: "main"});
  assert.equal(web.note().textContent, "claude starts a new session at the next mention.");
});

test("an answer for a group that was left is not shown in the next one", async () => {
  const web = await open([agent()]);
  web.reply(200, {command: "allmachine chat open claude general"});
  const clicked = web.button("Open session").click();
  await web.poll([], "website");
  await clicked;
  assert.equal(web.note().textContent, "");
  // The same for a refresh that was under way while the group changed.
  web.reply(200, chat([agent({name: "website-agent"})]));
  web.reply(200, chat([agent({name: "general-agent"})]));
  const slow = web.run("refresh")();
  web.run("choose")("general");
  await slow;
  await settle();
  assert.match(web.sent.at(-1).url, /group=general&last=100$/);
  assert.match(web.$("#agentRows").textContent, /general-agent/);
  assert.doesNotMatch(web.$("#agentRows").textContent, /website-agent/);
});

test("a button stays while nothing about the agents changed", async () => {
  const web = await open([agent()]);
  const before = web.button("Open session");
  await web.poll([agent()]);
  assert.equal(web.button("Open session"), before);
  await web.poll([agent({state: "working"})]);
  assert.equal(web.button("Open session").disabled, true);
});

test("a dropped request is said", async () => {
  const web = await open([agent({missed: true}), agent({name: "codex"})]);
  assert.match(web.rows()[0].textContent, /The computer did not answer\./);
  assert.doesNotMatch(web.rows()[1].textContent, /did not answer/);
});

test("two agents of one name are pointed out", async () => {
  const two = [agent({double: true}), agent({kind: "machine", origin: "pc", double: true})];
  const web = await open(two);
  // Outside the list that scrolls, where it is always seen whole.
  assert.equal(web.$("#agentRows").querySelectorAll(".agent-double").length, 0);
  assert.deepEqual(web.warned(), ["Two agents answer to @claude here: cloud desktop main and computer pc. Both run for each mention."]);
  await web.poll([...two, agent({kind: "machine", origin: "nas", double: true})]);
  assert.deepEqual(web.warned(), ["3 agents answer to @claude here: cloud desktop main, computer pc and computer nas. All of them run for each mention."]);
});

test("an agent's name puts the mention into the entry", async () => {
  const web = await open([agent()]);
  const field = web.$("#chatText");
  let focused = 0;
  field.focus = () => focused++;
  field.value = "look at this";
  web.button("claude").click();
  assert.equal(field.value, "@claude look at this");
  web.button("claude").click();
  assert.equal(field.value, "@claude look at this");
  assert.equal(focused, 2);
  assert.equal(web.button("claude").type, "button");
  field.value = "@claude\nand this";
  web.button("claude").click();
  assert.equal(field.value, "@claude\nand this");
  field.value = "@Claude hi";
  web.button("claude").click();
  assert.equal(field.value, "@Claude hi");
  field.value = "@claudette";
  web.button("claude").click();
  assert.equal(field.value, "@claude @claudette");
});

test("names are text", async () => {
  const web = await open([agent({name: "<b>x</b>", origin: "<i>y</i>"})]);
  assert.match(web.rows()[0].textContent, /<b>x<\/b>.*cloud desktop <i>y<\/i>/);
  assert.equal(web.$("#agentRows").querySelectorAll("b, i").length, 0);
  web.reply(200, {command: "<img src=x>"});
  await web.button("Open session").click();
  assert.equal(web.note().querySelector("code").textContent, "<img src=x>");
  assert.equal(web.note().querySelectorAll("img").length, 0);
});

test("a redraw leaves the keyboard where it was", async () => {
  const web = await open([agent(), agent({name: "codex"})]);
  for (const label of ["codex", "Open session"]) {
    const before = web.button(label, 1);
    before.focus();
    await web.poll([agent({state: label === "codex" ? "working" : "waiting"}), agent({name: "codex"})]);
    assert.notEqual(web.button(label, 1), before);
    assert.equal(web.focused(), web.button(label, 1));
  }
  // A button that can no longer be pressed hands over to the name in its row.
  web.button("Open session", 1).focus();
  await web.poll([agent(), agent({name: "codex", state: "working"})]);
  assert.equal(web.focused(), web.button("codex", 1));
});

test("the pressed button has the focus again after its request", async () => {
  const web = await open([agent()]);
  const pressed = web.button("Open session");
  web.reply(200, {command: "allmachine chat open claude general"});
  const clicked = pressed.click();
  // A browser takes the focus from a button that is disabled.
  web.document.activeElement = web.document.body;
  await clicked;
  assert.equal(web.focused(), pressed);
  // Not if the person has moved on meanwhile.
  web.reply(200, {command: "allmachine chat open claude general"});
  const again = pressed.click();
  web.$("#chatText").focus = Element.prototype.focus;
  web.$("#chatText").focus();
  await again;
  assert.equal(web.focused(), web.$("#chatText"));
});

test("the focus is not put into a group the person went on to", async () => {
  const web = await open([agent()]);
  let answer;
  web.reply(200, new Promise(resolve => { answer = resolve; }));
  const clicked = web.button("Open session").click();
  web.document.activeElement = web.document.body;
  // The same agent answers there too, so its button would be found.
  await web.poll([agent()], "website");
  answer({command: "allmachine chat open claude general"});
  await clicked;
  assert.equal(web.focused(), web.document.body);
  assert.equal(web.button("Open session").disabled, false);
});

test("on a phone the lists leave room for the messages", async () => {
  const css = await readFile(new URL("../../allmachine/web/style.css", import.meta.url), "utf8");
  const phone = css.split("\n").filter(line => line.startsWith("@media(max-width:700px)")).join("\n");
  assert.match(phone, /\.chat-shell aside\{[^}]*max-height:22dvh/);
  assert.match(phone, /#agentRows\{max-height:16dvh\}/);
  // It has to come after the rule for wide windows, or that one counts.
  assert.ok(css.lastIndexOf("#agentRows{max-height:16dvh}") > css.indexOf("#agentRows{display:grid"));
});

test("a server that names no agents shows none", async () => {
  const web = page();
  web.reply(200, {groups: [], messages: [{id: 1, group: "general", time: 1700000000, name: "owner", kind: "person", origin: "owner", text: "hello", mine: true}], last: 1});
  web.$("#chatAgents").hidden = true;
  web.load("marked.js");
  web.load("chat.js");
  await settle();
  assert.equal(web.$("#chatAgents").hidden, true);
  assert.equal(web.$("#agentRows").children.length, 0);
  assert.equal(web.$("#chatMessages").children.length, 1);
  assert.equal(web.$("#chatStatus").textContent, "");
});

// Types into the entry as a person would, with the caret at the end or where told.
function typing(web) {
  const field = web.$("#chatText");
  field.setSelectionRange = (start, end) => Object.assign(field, {selectionStart: start, selectionEnd: end});
  return {
    field,
    type(value, caret = value.length) {
      field.value = value;
      field.setSelectionRange(caret, caret);
      field.oninput();
    },
    press(key, more) {
      let held = false;
      field.onkeydown({key, preventDefault() { held = true; }, ...more});
      return held;
    },
    names: () => (web.$("#chatNames").hidden ? [] : web.$("#chatNames").children.map(row => row.children[0].textContent)),
    marked: () => web.$("#chatNames").children.find(row => row.getAttribute("aria-selected") === "true")?.children[0].textContent,
  };
}

test("typing @ offers online responders and people who wrote here", async () => {
  const web = await open([agent({name: "away", state: "offline"}), agent(), agent({name: "codex", kind: "machine", origin: "pc"})]);
  const said = (id, name, more) => ({id, name, kind: "person", origin: name, time: 1, text: "hi", mine: false, ...more});
  web.reply(200, {...chat([agent({name: "away", state: "offline"}), agent(), agent({name: "codex"})]), messages: [said(1, "anna"), said(2, "me", {mine: true}), said(3, "two words"), said(4, "Claude", {kind: "desktop"}), said(5, "retired", {kind: "desktop"}), said(6, "away", {kind: "machine"})]});
  await web.run("refresh")();
  const entry = typing(web);
  entry.type("@");
  // Oneself and names that cannot be mentioned are left out, and each name comes once.
  assert.deepEqual(entry.names(), ["@claude", "@codex", "@anna"]);
  await web.poll([agent({state: "offline"}), agent({name: "away"})]);
  assert.deepEqual(entry.names(), ["@away", "@anna"]);
  await web.poll([agent(), agent({name: "codex"})]);
  entry.type("ask @C");
  assert.deepEqual(entry.names(), ["@claude", "@codex"]);
  entry.type("mail anna@c");
  assert.deepEqual(entry.names(), []);
  entry.type("@nobody");
  assert.deepEqual(entry.names(), []);
});

test("keys choose a name, and Enter sends once there is nothing to choose", async () => {
  const web = await open([agent(), agent({name: "codex"})]);
  const entry = typing(web);
  let submitted = 0;
  web.$("#chatForm").requestSubmit = () => submitted++;
  entry.type("@c");
  assert.equal(entry.marked(), "@claude");
  assert.equal(entry.press("ArrowDown"), true);
  assert.equal(entry.marked(), "@codex");
  // A refresh keeps the choice.
  await web.poll([agent(), agent({name: "codex", state: "working"})]);
  assert.equal(entry.marked(), "@codex");
  entry.press("Enter");
  assert.equal(entry.field.value, "@codex ");
  assert.equal(submitted, 0);
  assert.deepEqual(entry.names(), []);
  entry.press("Enter");
  assert.equal(submitted, 1);
  // Up from the first goes to the last; Tab takes too, in the middle of a text.
  entry.type("hey @cl there", 7);
  entry.press("Tab");
  assert.equal(entry.field.value, "hey @claude there");
  assert.equal(entry.field.selectionStart, 12);
  entry.type("@c");
  entry.press("ArrowUp");
  assert.equal(entry.marked(), "@codex");
  // Escape closes it, a whole name needs no help, and Tab is the browser's again.
  entry.press("Escape");
  assert.deepEqual(entry.names(), []);
  assert.equal(entry.press("Tab"), false);
  entry.type("@Claude");
  entry.press("Enter");
  assert.equal(submitted, 2);
  // An input method's own Enter does nothing here.
  entry.type("@c");
  entry.press("Enter", {isComposing: true});
  assert.equal(entry.field.value, "@c");
  // A click takes a name; another group closes the list.
  web.$("#chatNames").children[1].click();
  assert.equal(entry.field.value, "@codex ");
  entry.type("@");
  await web.poll([], "website");
  assert.deepEqual(entry.names(), []);
});

test("only an eligible custom group offers deletion and confirming returns to general", async () => {
  const web = await open([]);
  const button = web.$("#chatDelete");
  assert.equal(button.hidden, true);
  await web.poll([], "website");
  assert.equal(button.hidden, true);
  const reply = chat([]);
  const group = {name: "planning", kind: "own", last: 0};
  reply.groups.push(group);
  web.reply(200, reply);
  web.run("choose")("planning");
  await settle();
  assert.equal(button.hidden, true);
  group.can_delete = true;
  web.reply(200, reply);
  await web.run("refresh")();
  assert.equal(button.hidden, false);
  web.agrees = false;
  await button.onclick();
  assert.match(web.asked[0], /planning.*messages/);
  assert.equal(web.posted().length, 0);
  web.agrees = true;
  web.reply(200, {deleted: "planning"});
  web.reply(200, chat([]));
  await button.onclick();
  await settle();
  assert.deepEqual({...web.posted()[0]}, {op: "delete", group: "planning", confirm: true});
  assert.equal(web.$("#chatTitle").textContent, "general");
  assert.equal(button.hidden, true);
});

test("a working agent shows what it does, for how long and what it did", async () => {
  const work = more => ({seconds: 154, now: ["editing", "chat.js"], steps: [["reading", "<b>.js"], ["testing", ""], ["editing", "chat.js"]], count: 12, ...more});
  const web = await open([agent({state: "working", work: work()}), agent({name: "old", state: "working"}), agent({name: "rests"})]);
  const box = () => web.rows()[0].querySelector(".agent-work");
  assert.equal(box().querySelector(".agent-now").textContent, "Editing chat.js");
  assert.equal(box().querySelector(".agent-time").textContent, "2m 34s");
  assert.equal(box().querySelector(".agent-count").textContent, "12 steps");
  assert.deepEqual(box().querySelectorAll("li").map(node => node.textContent), ["9 earlier", "Read <b>.js", "Ran tests", "Edited chat.js"]);
  // One that does not tell, and one that does nothing.
  assert.equal(web.rows()[1].querySelector(".agent-work").hidden, true);
  assert.equal(web.rows()[2].querySelector(".agent-work"), null);
  // News of it goes into the row that is there, which stays unfolded.
  const row = web.rows()[0];
  box().open = true;
  box().ontoggle();
  const others = [agent({name: "old", state: "working"}), agent({name: "rests"})];
  await web.poll([agent({state: "working", work: work({now: ["cooking", ""], seconds: 3700, count: 1, steps: []})}), ...others]);
  assert.equal(web.rows()[0], row);
  assert.equal(box().querySelector(".agent-now").textContent, "Working");
  assert.equal(box().querySelector(".agent-time").textContent, "1h 01m");
  assert.equal(box().querySelector(".agent-count").textContent, "1 step");
  // Also when the rows are drawn anew.
  await web.poll([agent({state: "working", work: work()})]);
  assert.notEqual(web.rows()[0], row);
  assert.equal(box().open, true);
  await web.poll([agent()]);
  assert.equal(box(), null);
});

test("chat formats Markdown and preserves mentions outside literal code", async () => {
  const web = await open([]);
  const render = web.run("chatMarkdown");
  const body = render("# Status\n\n**Done** *today* ~~old~~ @alex\n\n3. one\n4. two\n\n> quote\n\n`@inline`\n\n```js\n@code **raw** <img>\n```\n\nA | B\n---|---\n1 | 2");
  assert.equal(body.querySelector("h1").textContent, "Status");
  assert.equal(body.querySelector("strong").textContent, "Done");
  assert.equal(body.querySelector("em").textContent, "today");
  assert.equal(body.querySelector("del").textContent, "old");
  assert.equal(body.querySelector("ol").start, 3);
  assert.equal(body.querySelectorAll("li").length, 2);
  assert.equal(body.querySelector("blockquote").textContent, "quote");
  assert.deepEqual(body.querySelectorAll(".chat-mention").map(n => n.textContent), ["@alex"]);
  assert.equal(body.querySelector("pre").textContent, "@code **raw** <img>");
  assert.equal(body.querySelectorAll("th").length, 2);
  assert.equal(body.querySelectorAll("td").length, 2);
});

test("chat only creates web links and keeps images and HTML inert", async () => {
  const web = await open([]);
  const render = web.run("chatMarkdown");
  const body = render("[docs](https://example.org/help) [bad](javascript:alert(1)) [data](data:text/html,hi) ![pic](https://example.org/image)\n\n<img src=x onerror=alert(1)>\n<script>alert(1)</script>");
  assert.equal(body.querySelectorAll("img,script").length, 0);
  assert.match(body.textContent, /<img src=x/);
  assert.equal(body.querySelectorAll("a").length, 1);
  const link = body.querySelector("a");
  assert.equal(link.href, "https://example.org/help");
  assert.equal(link.rel, "noopener noreferrer");
  assert.equal(link.textContent, "docs");
});

test("a message shows its images, and only the server's", async () => {
  const web = await open([]);
  const id = "a".repeat(32);
  const node = web.run("messageNode")({name: "anna", origin: "anna", kind: "person", time: 1, text: "", images: [{id, type: "png", size: 9}, {id: "b".repeat(32), type: "png", size: 0}, {id: "x?y=//evil", type: "png", size: 9}]});
  assert.equal(node.querySelector(".chat-body"), null);
  assert.deepEqual(node.querySelectorAll("img").map(image => image.src), ["/api/chat-image?id=" + id]);
  assert.equal(node.querySelector("img").alt, "Image 1 from anna");
  assert.equal(node.querySelector("a").href, "/api/chat-image?id=" + id);
  assert.match(node.textContent, /no longer kept/);
});

test("images are sent before their message, and again after a failure only where needed", async () => {
  const web = await open([]);
  let made = 0;
  web.run("URL").createObjectURL = () => "blob:" + ++made;
  web.run("URL").revokeObjectURL = () => {};
  const file = (name, type = "image/png", size = 10) => ({name, type, size});
  const submit = () => web.$("#chatForm").onsubmit({preventDefault() {}});
  const shown = () => web.$("#chatAttached").querySelectorAll("img").map(image => image.alt);
  await web.run("attach")([file("a.png"), file("notes.pdf", "application/pdf"), file("b.gif", "image/gif", 6e6)]);
  assert.deepEqual(shown(), ["a.png"]);
  assert.match(web.$("#chatStatus").textContent, /larger than 5 MB/);
  await web.run("attach")([1, 2, 3, 4].map(n => file(`${n}.png`)));
  assert.deepEqual(shown(), ["a.png", "1.png", "2.png", "3.png"]);
  assert.match(web.$("#chatStatus").textContent, /at most 4/);
  for (let n = 0; n < 2; n++) web.$("#chatAttached").querySelectorAll("button")[1].click();
  assert.deepEqual(shown(), ["a.png", "3.png"]);
  // The second one does not arrive: what was written stays, and the first is not sent twice.
  const real = web.run("fetch"), sent = [];
  const answers = [{image: "one"}, null, {image: "two"}];
  web.run("window").fetch = async (url, options) => {
    if (url !== "/api/chat-image") return real(url, options);
    sent.push(options.body.name);
    const answer = answers.shift();
    return {ok: !!answer, status: answer ? 200 : 503, json: async () => answer || {detail: "Not now."}};
  };
  await submit();
  assert.equal(web.$("#chatStatus").textContent, "Not now.");
  assert.deepEqual(shown(), ["a.png", "3.png"]);
  assert.deepEqual(web.posted(), []);
  web.reply(200, {id: 1, group: "general"});
  web.reply(200, chat([]));
  await submit();
  assert.deepEqual(sent, ["a.png", "3.png", "3.png"]);
  assert.equal(JSON.stringify(web.posted()), JSON.stringify([{op: "post", group: "general", text: "", images: ["one", "two"]}]));
  assert.equal(web.$("#chatAttached").hidden, true);
  assert.equal(web.$("#chatSend").disabled, false);
});
