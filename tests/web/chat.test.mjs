import assert from "node:assert/strict";
import test from "node:test";

import {page} from "./dom.mjs";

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
  web.run("window").open = (...args) => { web.opened.push(args); return null; };
  web.run("window").confirm = question => { web.asked.push(question); return web.agrees; };
  web.agrees = true;
  web.reply(200, chat(responders));
  web.load("chat.js");
  await settle();
  web.rows = () => web.$("#agentRows").children;
  web.button = (label, row = 0) => web.rows()[row].querySelectorAll("button").find(node => node.textContent === label);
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
    agent(),
    agent({name: "codex", kind: "machine", origin: "pc", state: "working"}),
    agent({name: "helper", state: "waiting"}),
  ]);
  assert.equal(web.$("#chatAgents").hidden, false);
  const text = web.rows().map(row => row.textContent);
  assert.match(text[0], /claude.*cloud desktop main.*idle/);
  assert.match(text[1], /codex.*computer pc.*working/);
  assert.match(text[2], /helper.*in use in the app/);
  // Those that are away come last, and quietly.
  assert.match(text[3], /away.*offline/);
  assert.match(web.rows()[3].className, /offline/);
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
  const warned = () => web.$("#agentRows").querySelectorAll(".agent-double").map(node => node.textContent);
  assert.deepEqual(warned(), ["Two agents answer to @claude here: cloud desktop main and computer pc. Both run for each mention."]);
  await web.poll([...two, agent({kind: "machine", origin: "nas", double: true})]);
  assert.deepEqual(warned(), ["3 agents answer to @claude here: cloud desktop main, computer pc and computer nas. All of them run for each mention."]);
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
