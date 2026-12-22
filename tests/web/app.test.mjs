import assert from "node:assert/strict";
import test from "node:test";

import {page} from "./dom.mjs";

const SCRIPTS = ["theme.js", "app.js", "admin.js", "desktops.js", "integrations.js", "settings.js"];

test("every dashboard script loads", () => {
  const web = page(...SCRIPTS);
  assert.equal(typeof web.run("request"), "function");
  assert.equal(typeof web.run("status"), "function");
});

test("a notice has a close button and hides itself", () => {
  const web = page("app.js");
  web.run('showNotice("Saved.")');
  const box = web.$("#notice");
  assert.equal(box.hidden, false);
  assert.equal(box.querySelector("span").textContent, "Saved.");
  const close = box.querySelector(".dismiss");
  assert.equal(close.attributes["aria-label"], "Dismiss");
  web.wait(7);
  assert.equal(box.hidden, false);
  web.wait(2);
  assert.equal(box.hidden, true);
  web.run('showNotice("Again.")');
  box.querySelector(".dismiss").click();
  assert.equal(box.hidden, true);
});

test("an error stays longer than a notice and a new one restarts the wait", () => {
  const web = page("app.js");
  web.run('showError("First.")');
  web.wait(15);
  web.run('showError("Second.")');
  web.wait(15);
  assert.equal(web.$("#error").hidden, false);
  assert.equal(web.$("#error").querySelector("span").textContent, "Second.");
  web.wait(6);
  assert.equal(web.$("#error").hidden, true);
});

test("the disconnected message stays, and stays closed once closed", () => {
  const web = page("app.js");
  web.run("showError(RETRYING)");
  const box = web.$("#error");
  web.wait(600);
  assert.equal(box.hidden, false);
  box.querySelector(".dismiss").click();
  assert.equal(box.hidden, true);
  // The next failed poll reports the same thing and must not reopen it.
  web.run("showError(RETRYING)");
  assert.equal(box.hidden, true);
  // Another message, or the same one after a reconnect, shows again.
  web.run('showError("")');
  web.run("showError(RETRYING)");
  assert.equal(box.hidden, false);
});

test("a message is shown as text, never as markup", () => {
  const web = page("app.js");
  web.run('showError("<img src=x onerror=alert(1)>")');
  const span = web.$("#error").querySelector("span");
  assert.equal(span.textContent, "<img src=x onerror=alert(1)>");
  assert.equal(span.children.length, 0);
});

test("a request that raises privileges asks for the password and sends it again", async () => {
  const web = page("app.js");
  web.reply(428, "Confirm with your password.");
  web.reply(200, {done: true});
  const pending = web.run('request("manage",{op:"create",name:"second",role:"admin"})');
  await new Promise(resolve => setImmediate(resolve));
  const dialog = web.$("#confirmDialog");
  assert.equal(dialog.open, true);
  web.$("#confirmPassword").value = "an-example-password";
  web.$("#confirmForm").onsubmit({preventDefault() {}});
  assert.deepEqual(await pending, {done: true});
  assert.equal(web.sent.length, 2);
  assert.equal(web.sent[0].body.authorize, undefined);
  assert.equal(web.sent[1].body.authorize, "an-example-password");
  assert.equal(web.sent[1].body.name, "second");
  // The field does not keep what was typed.
  assert.equal(web.$("#confirmPassword").value, "");
});

test("cancelling the password prompt changes nothing", async () => {
  const web = page("app.js");
  web.reply(428, "Confirm with your password.");
  const pending = web.run('request("nfs",{op:"attach",id:"media"})');
  await new Promise(resolve => setImmediate(resolve));
  web.$("#confirmNo").click();
  await assert.rejects(pending, /password was not given/);
  assert.equal(web.sent.length, 1);
});

test("a wrong password is reported and not asked for in a loop", async () => {
  const web = page("app.js");
  web.reply(428, "Confirm with your password.");
  web.reply(403, "Incorrect password.");
  const pending = web.run('request("manage",{op:"role",name:"second",role:"admin"})');
  await new Promise(resolve => setImmediate(resolve));
  web.$("#confirmPassword").value = "not-the-password";
  web.$("#confirmForm").onsubmit({preventDefault() {}});
  await assert.rejects(pending, /Incorrect password/);
  assert.equal(web.sent.length, 2);
});

test("a failed request reports the server's sentence, cut to a readable length", async () => {
  const web = page("app.js");
  web.reply(409, "x".repeat(500));
  await assert.rejects(web.run('request("storage",{})'), error => error.message.length === 200);
});

test("a signed-out state request shows the sign-in page", async () => {
  const web = page("app.js");
  web.reply(401, "");
  assert.equal(await web.run('request("state")'), null);
  assert.equal(web.$("#login").hidden, false);
});

test("the question dialog answers yes only on its confirm button", async () => {
  const web = page("app.js");
  let answer = web.run('ask("Remove it? This cannot be undone.","Remove")');
  assert.equal(web.$("#askTitle").textContent, "Remove it?");
  assert.equal(web.$("#askText").textContent, "This cannot be undone.");
  web.$("#askYes").click();
  assert.equal(await answer, true);
  answer = web.run('ask("Remove it?")');
  web.$("#askNo").click();
  assert.equal(await answer, false);
});

test("machine usage lists only the figures a machine reports", () => {
  const web = page("app.js");
  const summary = web.run("resourceSummary");
  assert.equal(summary({online: true, metrics: {cpu: 5, memory: 44, disk: 51}}), "CPU 5% · RAM 44% · Disk 51%");
  assert.equal(summary({online: true, metrics: {cpu: 5, disk: "?"}}), "CPU 5%");
  assert.equal(summary({online: false, metrics: {cpu: 5}}), "");
  assert.equal(web.run("activeJob")({status: "running"}), true);
  assert.equal(web.run("activeJob")({status: "success"}), false);
});

test("a temporary machine's remaining time reads in the largest useful unit", () => {
  const web = page("app.js");
  const left = web.run("timeLeft");
  assert.equal(left(1000 + 30, 1000), "ends in under a minute");
  assert.equal(left(1000 + 25 * 60, 1000), "ends in 25 min");
  assert.equal(left(1000 + 4 * 3600, 1000), "ends in 4 h");
  assert.equal(left(1000 + 4 * 3600 + 20 * 60, 1000), "ends in 4 h 20 min");
  assert.equal(left(1000 + 72 * 3600, 1000), "ends in 3 days");
  assert.equal(left(900, 1000), "ends in under a minute");
});

test("the temporary option asks for a name, services and a time, nothing else", () => {
  const web = page("app.js", "admin.js", "desktops.js", "integrations.js");
  web.run('current={me:{role:"admin"},client_version:"0.0.0"}');
  web.run('installKind="temporary";integrationControls()');
  // Served over HTTPS to an administrator in the stand-in page.
  assert.equal(web.$("#temporaryKind").hidden, false);
  assert.equal(web.$("#temporaryHours").hidden, false);
  assert.equal(web.$("#startupRow").hidden, true);
  assert.equal(web.$("#permissionsInstall").hidden, true);
  assert.equal(web.$("#personalize").hidden, true);
  assert.equal(web.$("#integrationDownload").hidden, true);
  assert.equal(web.$("#copyInstall").textContent, "Copy temporary command");
  assert.match(web.$("#installHelp").textContent, /installs nothing/);
  // Someone who is not an administrator is not offered it.
  web.run('current={me:{role:"operator"},client_version:"0.0.0"}');
  web.run("integrationControls()");
  assert.equal(web.$("#temporaryKind").hidden, true);
  assert.equal(web.run("installKind"), "client");
});

test("Integrations lists the Proxmox hosts and each desktop's permissions on the chosen one", () => {
  const web = page("app.js", "admin.js");
  const host = {
    name: "lab", url: "https://pve.lan:8006", token: "allmachine@pve!agents", fingerprint: "AB:".repeat(31) + "AB",
    pool: "", storage: "local-lvm", backup: "", bridge: "vmbr0",
    limits: {guests: 16, cores: 8, memory: 16384, disk: 200},
    grants: {d1: ["view", "power"]},
  };
  const permissions = {view: "See", power: "Power", delete: "Delete"};
  const desktops = [{id: "d1", name: "Agent desktop"}, {id: "d2", name: "Design"}, {id: "d3", name: "Gone", deleted: true}];
  web.run("adminData={}");
  // One host is opened straight away.
  web.run("renderProxmox")({hosts: [host], permissions}, desktops);
  assert.equal(web.$("#proxmoxForm").hidden, false);
  assert.equal(web.$("#proxmoxHosts").children.length, 2);
  assert.equal(web.$("#proxmoxHosts").children[1].textContent, "Add another host");
  const rows = web.$("#proxmoxGrants").children;
  assert.equal(rows.length, 2);
  const ticks = rows[0].querySelectorAll("input").map(input => [input.name, input.checked]);
  assert.deepEqual(ticks, [["view", true], ["power", true], ["delete", false]]);
  assert.equal(rows[1].querySelectorAll("input").some(input => input.checked), false);
  assert.match(web.$("#proxmoxState").textContent, /Connected to https:\/\/pve\.lan:8006/);
  assert.equal(web.$("#proxmoxDisconnect").hidden, false);
  assert.match(web.$("#proxmoxAccessTitle").textContent, /on lab$/);
  // With several hosts nothing is opened until one is picked.
  web.run("proxmoxChosen=null");
  web.run("renderProxmox")({hosts: [host, {...host, name: "office", grants: {}}], permissions}, desktops);
  assert.equal(web.$("#proxmoxHosts").children.length, 3);
  assert.equal(web.$("#proxmoxForm").hidden, true);
  assert.equal(web.$("#proxmoxAccess").hidden, true);
  // None connected: only the button to add one.
  web.run("renderProxmox")({hosts: [], permissions}, []);
  assert.equal(web.$("#proxmoxHosts").children[0].textContent, "Add a Proxmox host");
  assert.equal(web.$("#proxmoxForm").hidden, true);
});

test("the Windows option gives a PowerShell command and leaves out what Windows cannot do yet", async () => {
  const web = page("app.js", "admin.js", "desktops.js", "integrations.js");
  web.run('current={me:{role:"admin"},client_version:"0.0.0"}');
  web.run('installKind="windows";integrationControls()');
  assert.equal(web.$("#guiOnly").hidden, false);
  // Updates can be requested from the dashboard; configuration not yet.
  assert.equal(web.$("#permissionsInstall").hidden, false);
  assert.equal(web.$("#remoteConfigRow").hidden, true);
  assert.equal(web.$("#integrationDownload").hidden, true);
  assert.equal(web.$("#startupLabel").textContent, "Start when signing in to Windows");
  assert.match(web.$("#installHelp").textContent, /PowerShell/);
  web.reply(200, {url: "https://work.example.org/api/install", token: "tok-123"});
  web.$("#integrationsDialog").open = true;
  await web.$("#integrationForm").onsubmit({preventDefault() {}});
  assert.equal(
    web.$("#installCommand").textContent,
    "irm 'https://work.example.org/api/install' -Headers @{Authorization='Allmachine-Install tok-123'} | iex",
  );
  assert.equal(web.sent[0].body.kind, "windows");
  // The temporary option still has its own text.
  web.run('installKind="temporary";integrationControls()');
  assert.match(web.$("#installHelp").textContent, /installs nothing/);
});
