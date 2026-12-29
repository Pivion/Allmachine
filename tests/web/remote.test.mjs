import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {fileURLToPath} from "node:url";

import {page} from "./dom.mjs";

const SOURCE = readFileSync(fileURLToPath(new URL("../../allmachine/web/remote.js", import.meta.url)), "utf8");

// The page with a stand-in for the viewer, which is a module of its own.
function open() {
  const web = page();
  web.run(`
    location.search="?machine=pc";
    navigator.maxTouchPoints=0;
    globalThis.said=[];
    class Listener{
      heard={};
      addEventListener(name,run){this.heard[name]=run;}
      tell(name,event={}){this.heard[name]?.(event);}
      focus(){}
      disconnect(){}
    }
    globalThis.WebSocket=class extends Listener{
      constructor(url){super();this.url=url;globalThis.channel=this;}
      send(text){said.push(text);}
    };
    globalThis.RFB=class extends Listener{
      viewOnly=false;
      constructor(target,connection){super();this.connection=connection;globalThis.viewer=this;}
    };
  `);
  web.run(SOURCE.replace(/^import RFB .*$/m, ""));
  return web;
}
const hear = (web, data) => web.run(`channel.tell("message",{data:${data}})`);

test("a window with administrator rights is explained, with a way out", () => {
  const web = open();
  assert.equal(web.run("viewer.connection===channel && channel.url"), "wss://work.example.org/api/remote/pc");
  hear(web, "new ArrayBuffer(8)");
  hear(web, '"input-window"');
  assert.equal(web.$("#blocked").hidden, false);
  assert.match(web.$("#blockedWhy").textContent, /administrator rights/);
  assert.equal(web.$("#showDesktop").hidden, false);
  web.$("#showDesktop").onclick();
  assert.deepEqual([...web.run("said")], ["show-desktop"]);
  hear(web, '"input-free"');
  assert.equal(web.$("#blocked").hidden, true);
});

test("a protected screen has no way out from here", () => {
  const web = open();
  hear(web, '"input-prompt"');
  assert.equal(web.$("#blocked").hidden, false);
  assert.match(web.$("#blockedWhy").textContent, /only be used at that computer/);
  assert.equal(web.$("#showDesktop").hidden, true);
});

test("who only watches changes nothing, and an ended session says nothing", () => {
  const web = open();
  hear(web, '"input-window"');
  web.$("#view").onclick();
  assert.equal(web.$("#blocked").hidden, false);
  assert.equal(web.$("#showDesktop").hidden, true);
  web.$("#view").onclick();
  assert.equal(web.$("#showDesktop").hidden, false);
  web.run('viewer.tell("disconnect")');
  assert.equal(web.$("#blocked").hidden, true);
  hear(web, '"something else"');
  assert.equal(web.$("#blocked").hidden, true);
});
