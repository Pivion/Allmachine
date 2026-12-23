import assert from "node:assert/strict";
import test from "node:test";

import {page} from "./dom.mjs";

const NOTE = {id: 7, project: "website", file: "app.js", text: "<img src=x onerror=alert(1)>\nsecond", name: "claude", kind: "desktop", origin: "main", origin_name: "Agent desktop", time: 1700000000, edited: null, editor: null};
const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve)); };

async function open(data) {
  const web = page();
  web.reply(200, data);
  web.load("notes.js");
  await settle();
  return web;
}

test("notes are shown as text, with their project, file and author", async () => {
  const web = await open({working: [{project: "", text: "tidying up", name: "codex", kind: "machine", origin: "pc", origin_name: "My PC", since: 1700000000}], notes: [NOTE], more: true});
  const [card, more] = web.$("#notes").children;
  assert.equal(card.children[1].textContent, NOTE.text);
  assert.equal(card.querySelectorAll("img").length, 0);
  assert.match(card.children[0].textContent, /websiteapp\.js/);
  assert.match(card.children[2].textContent, /^#7 · claude · cloud desktop Agent desktop · /);
  assert.match(more.textContent, /There are more/);
  assert.match(web.$("#working").textContent, /No projecttidying upcodex · computer My PC/);
});

test("an empty page says so", async () => {
  const web = await open({working: [], notes: [], more: false});
  assert.equal(web.$("#notes").textContent, "No notes yet.");
  assert.match(web.$("#working").textContent, /No agent/);
});

test("a note is deleted only after a yes", async () => {
  const web = await open({working: [], notes: [NOTE], more: false});
  const button = web.$("#notes").querySelector("button");
  web.run("confirm=()=>false");
  await button.onclick();
  assert.equal(web.sent.filter(item => item.body).length, 0);
  web.run("confirm=()=>true");
  web.reply(200, {id: 7});
  web.reply(200, {working: [], notes: [], more: false});
  await button.onclick();
  assert.equal(JSON.stringify(web.sent.find(item => item.body).body), JSON.stringify({op: "remove", id: 7}));
  assert.equal(web.$("#notes").textContent, "No notes yet.");
});
