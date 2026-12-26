import assert from "node:assert/strict";
import test from "node:test";

import {page} from "./dom.mjs";

const SCRIPTS = ["theme.js", "app.js", "admin.js", "desktops.js", "apps.js", "integrations.js", "settings.js"];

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

test("port tunnels are shown per computer and changed only where the computer allows it", async () => {
  const web = page("app.js", "settings.js", "admin.js");
  // An action that fails is to fail this test, not only show a message.
  web.run("failure=e=>{throw e}");
  const catalog = [{machine: "alpha", public: 18080, proto: "tcp", name: "web"}, {machine: "beta", public: 53, proto: "udp", name: ""}];
  const data = {
    catalog,
    machines: [
      {name: "alpha", known: true, enabled: true, remote: false, offered: "18080", publish: [{port: 8080, public: 18080, proto: "tcp", name: "web"}], use: []},
      {name: "beta", known: true, enabled: true, remote: true, offered: "53/udp", publish: [{port: 53, public: 53, proto: "udp", name: ""}],
        use: [{machine: "gone", public: 9000, proto: "tcp", local: 9001, state: "waiting", error: "Not published right now."}]},
      {name: "old", known: false, enabled: true, remote: false, offered: "8080", publish: [], use: []},
    ],
    tunnels: [
      {id: "a1", proto: "tcp", source: "alpha", port: 18080, target: "main", local: 9000, by: "main", lasting: false, connections: 1},
      {id: "b2", proto: "tcp", source: "alpha", port: 18080, target: "beta", local: 18080, by: "beta", lasting: true, connections: 0},
    ],
  };
  web.run("adminData={}");
  web.run("adminData").tunnels = data;
  web.run("renderTunnels")(data);
  const [alpha, beta, old] = web.$("#tunnelMachines").children;
  // Read-only where remote configuration is not allowed, or the client is older.
  assert.match(alpha.textContent, /On · publishes 8080 as 18080 · web · uses nothing\./);
  assert.match(alpha.textContent, /allow remote configuration on that computer/);
  assert.match(old.textContent, /Its client is older/);
  assert.equal(alpha.children.some(node => node.tagName === "BUTTON"), false);
  // Only a tunnel opened by a command has a Close button.
  const [byCommand, kept] = web.$("#tunnelList").children;
  assert.equal(byCommand.children.length, 2);
  assert.equal(kept.children.length, 1);
  assert.match(kept.textContent, /kept by beta's settings/);
  // beta can be changed: take alpha's port on another local port, keep the one that is away.
  const takes = beta.children.filter(node => node.className === "tunnel-rows")[1];
  assert.equal(takes.children.length, 2);
  assert.match(takes.children[0].textContent, /alpha:18080 · web/);
  const [label, , local] = takes.children[0].children;
  label.children[0].checked = true;
  local.value = "8081";
  takes.children[0].oninput();
  assert.equal(beta.dataset.dirty, "1");
  // A refresh while someone edits keeps their block.
  web.run("renderTunnels")(data);
  assert.equal(web.$("#tunnelMachines").children[1], beta);
  web.reply(200, {...data, machines: data.machines});
  await beta.children.at(-1).onclick();
  const saved = web.sent.find(item => /tunnel-config$/.test(item.url));
  assert.deepEqual(saved.body, {
    machine: "beta",
    settings: {
      enabled: true,
      publish: [{port: 53, public: 53, proto: "udp", name: ""}],
      use: [{machine: "alpha", public: 18080, proto: "tcp", local: 8081}, {machine: "gone", public: 9000, proto: "tcp", local: 9001}],
    },
  });
  assert.notEqual(web.$("#tunnelMachines").children[1], beta);
});

test("a machine's Configure dialog holds its port tunnels beside the other services", async () => {
  const web = page("app.js", "admin.js", "desktops.js", "integrations.js");
  web.run('current={me:{role:"admin"},client_version:"0.0.0"}');
  web.run("failure=e=>{throw e}; settings=async()=>{}");
  const desired = {worker: true, metrics: true, commands: true, terminal: false, desktop: false, autostart: true, timeout: 1800};
  const tunnels = {
    catalog: [{machine: "alpha", public: 18080, proto: "tcp", name: "web"}],
    machines: [{name: "beta", known: true, enabled: false, remote: true, offered: "none", publish: [], use: []}],
    tunnels: [],
  };
  web.run("adminData={}");
  Object.assign(web.run("adminData"), {tunnels, configuration: {general: {tunnel_access: "admin"}}});
  const field = name => web.$("#integrationForm").elements.namedItem(name);
  for (const [name, type] of [["commands", "checkbox"], ["folders", "checkbox"], ["tunnels", "checkbox"]]) Object.assign(field(name), {name, type});
  web.run("integrationEditor")({id: "beta", name: "Beta"}, {kind: "client", desired, folder_service: false});
  // Folders and port tunnels are switches like the others.
  assert.deepEqual([field("folders").checked, field("folders").disabled, field("tunnels").checked, field("tunnels").disabled], [false, false, false, false]);
  assert.equal(web.$("#servicesNote").hidden, true);
  const ports = web.$("#deviceTunnels").children[0], block = ports.children[1];
  // Its ports are shown once it is on, and nothing about tunnels is sent before.
  assert.equal(ports.hidden, true);
  assert.equal(block.dataset.dirty, undefined);
  field("tunnels").checked = true;
  field("tunnels").onchange();
  assert.equal(ports.hidden, false);
  const takes = block.children.filter(node => node.className === "tunnel-rows")[1];
  takes.children[0].children[0].children[0].checked = true;
  assert.equal(JSON.stringify(block.collect()), JSON.stringify({enabled: true, publish: [], use: [{machine: "alpha", public: 18080, proto: "tcp", local: 18080}]}));
  assert.equal(block.dataset.dirty, "1");
  // What is sent: folders beside the list an older client is strict about, and the tunnels.
  field("folders").checked = true;
  await web.$("#integrationForm").onsubmit({preventDefault() {}});
  const [config, tunnel] = web.sent.filter(item => item.body).map(item => item.body);
  assert.equal(config.folders, true);
  assert.deepEqual([config.settings.folders, config.settings.tunnels, config.settings.commands], [undefined, undefined, true]);
  assert.equal(tunnel.settings.enabled, true);
  // A computer that is away, or with an older client, cannot be asked.
  web.sent.length = 0;
  web.run("adminData").tunnels = tunnels;
  web.run("integrationEditor")({id: "gone", name: "Gone"}, {kind: "client", desired});
  assert.deepEqual([field("folders").disabled, field("tunnels").disabled], [true, true]);
  assert.match(web.$("#servicesNote").textContent, /Folders: update this client.*Port tunnels: the computer has to be online with client 0\.16\.0 or newer/);
  await web.$("#integrationForm").onsubmit({preventDefault() {}});
  assert.equal("folders" in web.sent.find(item => item.body).body, false);
  // A new installation has no ports to set, and both switches.
  web.run("integrationEditor")();
  assert.equal(web.$("#deviceTunnels").hidden, true);
  assert.deepEqual([field("folders").disabled, field("tunnels").disabled], [false, false]);
});

test("Clients has a tab for each platform and comes back to the Linux type that was chosen", () => {
  const web = page("app.js", "admin.js", "desktops.js");
  web.run('current={me:{role:"admin"},client_version:"0.0.0"}');
  const dialog = web.$("#integrationsDialog"), el = web.run("el");
  const make = (key, value) => { const node = el("button", value); node.dataset[key] = value; return node; };
  const kinds = ["client", "cli", "temporary"].map(value => make("kind", value)), platforms = ["linux", "windows"].map(value => make("platform", value));
  dialog.querySelectorAll = selector => selector === "[data-kind]" ? kinds : platforms;
  web.load("integrations.js");
  web.run("integrationEditor")();
  assert.equal(web.$("#integrationsTitle").textContent, "Clients");
  const state = () => [web.run("installKind"), web.$("#linuxClients").hidden, web.$("#windowsClients").hidden, ...platforms.map(tab => tab.getAttribute("aria-selected"))];
  assert.deepEqual(state(), ["client", false, true, "true", "false"]);
  kinds[1].onclick();
  platforms[1].onclick();
  assert.deepEqual(state(), ["windows", true, false, "false", "true"]);
  platforms[0].onclick();
  assert.deepEqual(state(), ["cli", false, true, "true", "false"]);
  // An installed computer has its platform and type already.
  web.run('adminData={configuration:{general:{tunnel_access:"admin"}}}');
  web.run("integrationEditor")({id: "pc", name: "PC"}, {kind: "windows", desired: {}});
  assert.equal(web.$("#clientPlatforms").hidden, true);
  assert.equal(web.$("#linuxClients").hidden, true);
  assert.equal(web.$("#integrationsTitle").textContent, "Configure PC");
});

test("a page that missed a file waits for the server and loads again, but not in circles", async () => {
  const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve)); };
  const web = page();
  const heard = {}, kept = new Map();
  let reloads = 0;
  web.run("(listen,store,reload)=>{addEventListener=listen;sessionStorage=store;location.reload=reload;}")(
    (kind, handler, capture) => { if (kind === "error") Object.assign(heard, {handler, capture}); },
    {getItem: key => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value)}, () => { reloads++; });
  web.load("theme.js");
  // Only a listener that captures hears of a script or a stylesheet.
  assert.equal(heard.capture, true);
  heard.handler({target: {tagName: "IMG", src: "/x.png"}});
  heard.handler({target: undefined});
  web.wait(1);
  assert.equal(web.sent.length, 0);
  web.reply(503);
  web.reply(200);
  heard.handler({target: {tagName: "LINK", rel: "stylesheet", href: "/style.css"}});
  heard.handler({target: {tagName: "SCRIPT", src: "/desktops.js"}});
  web.wait(1);
  await settle();
  assert.equal(reloads, 0);
  web.wait(1);
  await settle();
  assert.deepEqual(web.sent.map(item => item.url), ["/style.css", "/style.css"]);
  assert.equal(reloads, 1);
  // Four times in two minutes, then it stays as it is.
  kept.set("allmachine-loaded-again", JSON.stringify([1, 2, 3, 4].map(() => Date.now())));
  web.sent.length = 0;
  web.load("theme.js");
  heard.handler({target: {tagName: "SCRIPT", src: "/desktops.js"}});
  web.wait(5);
  await settle();
  assert.equal(web.sent.length, 0);
});

test("a settings form is sent by a button outside it too", async () => {
  const web = page("app.js", "admin.js", "desktops.js", "apps.js", "integrations.js", "settings.js");
  const form = web.$("#generalForm"), save = web.run("el")("button", "Save");
  Object.assign(form.elements.namedItem("server_name"), {name: "server_name", value: " Mine "});
  form.querySelector = () => null;
  const sent = form.onsubmit({preventDefault() {}, currentTarget: form, submitter: save});
  assert.equal(save.disabled, true);
  await sent;
  assert.equal(save.disabled, false);
  const body = web.sent.find(item => item.body).body;
  assert.equal(body.section, "general");
  assert.equal(body.values.server_name, "Mine");
  // Each page sends the settings as a whole, with its own part changed.
  web.run('adminData={configuration:{general:{server_name:"Mine",notes_enabled:false}}}');
  const notes = web.$("#notesForm");
  Object.assign(notes.elements.namedItem("notes_enabled"), {name: "notes_enabled", type: "checkbox", checked: true});
  web.sent.length = 0;
  await notes.onsubmit({preventDefault() {}, currentTarget: notes, submitter: save});
  assert.equal(JSON.stringify(web.sent.find(item => item.body).body.values), JSON.stringify({server_name: "Mine", notes_enabled: true}));
});

test("cloud apps are switched on in Settings, with the desktops that may publish", async () => {
  const web = page("app.js", "admin.js", "desktops.js", "apps.js", "integrations.js", "settings.js");
  const desktops = [{id: "main", name: "<b>Dev</b>"}, {id: "d1", name: "Test"}], form = web.$("#cloudAppsForm");
  const enabled = form.elements.namedItem("enabled");
  Object.assign(enabled, {name: "enabled", type: "checkbox"});
  web.run("renderCloudAppsSettings")({enabled: false, supported: true, publishers: ["d1"]}, desktops);
  const labels = web.$("#cloudAppsPublishers").children;
  assert.deepEqual(labels.map(label => label.textContent), ["<b>Dev</b>", "Test"]);
  assert.deepEqual(labels.map(label => label.querySelector("input").checked), [false, true]);
  assert.equal(enabled.checked, false);
  assert.equal(enabled.disabled, false);
  assert.equal(web.$("#cloudAppsOld").hidden, true);
  enabled.checked = true;
  labels[0].querySelector("input").checked = true;
  const save = web.run("el")("button", "Save");
  form.querySelector = () => save;
  web.reply(200, {});
  await form.onsubmit({preventDefault() {}, currentTarget: form});
  const sent = web.sent.find(item => item.body);
  assert.match(sent.url, /\/api\/apps$/);
  assert.equal(JSON.stringify(sent.body), JSON.stringify({op: "configure", enabled: true, publishers: ["main", "d1"]}));
  // An older manager cannot run them, but what is on can be switched off.
  web.run("renderCloudAppsSettings")({enabled: false, supported: false, publishers: []}, desktops);
  assert.equal(enabled.disabled, true);
  assert.equal(web.$("#cloudAppsOld").hidden, false);
  web.run("renderCloudAppsSettings")({enabled: true, supported: false, publishers: []}, desktops);
  assert.equal(enabled.disabled, false);
});

test("a desktop is recreated only for the settings that need it", () => {
  const web = page("app.js", "admin.js", "desktops.js");
  const before = {cores: 2, memory: 4, workspace: true, apps: [], packages: [], software: false, control: "off", node: "", render: false, encode: false};
  const needs = after => web.run("needsRecreate")(before, {...before, ...after});
  web.run("adminData={desktops:{live_limits:true}}");
  assert.equal(needs({}), false);
  assert.equal(needs({control: "read"}), false);
  assert.equal(needs({cores: 4, memory: 8}), false);
  assert.equal(needs({cores: 0}), true);
  assert.equal(needs({software: true}), true);
  assert.equal(needs({apps: ["blender"]}), true);
  assert.equal(needs({workspace: false}), true);
  // A host whose manager is older still recreates for a limit.
  web.run("adminData={desktops:{live_limits:false}}");
  assert.equal(needs({cores: 4}), true);
  assert.equal(needs({control: "read"}), false);
});

test("the Windows option gives a PowerShell command and leaves out what Windows cannot do yet", async () => {
  const web = page("app.js", "admin.js", "desktops.js", "integrations.js");
  web.run('current={me:{role:"admin"},client_version:"0.0.0"}');
  web.run('installKind="windows";integrationControls()');
  assert.equal(web.$("#guiOnly").hidden, false);
  // Configuration and updates from the dashboard can be allowed, as on Linux.
  assert.equal(web.$("#permissionsInstall").hidden, false);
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

const APP = {id: "a1", name: "<b>Board</b>", description: "<img src=x>", desktop: "Dev", publisher: "main", version: 2,
  status: "healthy", step: "", error: "", outdated: false, icon: "", url: "/api/app-open?id=a1",
  apis: [{name: "check"}], callers: [], card: null, said: null, actions: [], settings: [],
  permissions: [], wants: false, waiting: null, trusted: false};
const DESKTOPS = [{id: "main", name: "Dev"}, {id: "d1", name: "Other"}];
const appPage = () => page("app.js", "admin.js", "desktops.js", "apps.js");
const button = (node, label) => node.querySelectorAll("button").find(item => item.textContent === label);

test("what an app says about itself is shown as text", () => {
  const card = appPage().run("cloudAppCard")(APP, DESKTOPS);
  assert.match(card.textContent, /<b>Board<\/b>/);
  assert.equal(card.querySelectorAll("b").length + card.querySelectorAll("img").length, 0);
});

test("a card leaves out the description, the version, who published it and its functions", () => {
  const card = appPage().run("cloudAppCard")({...APP, version: 7}, DESKTOPS);
  assert.doesNotMatch(card.textContent, /<img src=x>|7|[Vv]ersion|published|agents|check/);
});

test("buttons and menu entries of an app have short names", () => {
  const web = appPage();
  const high = ASKED.map(item => ({...item, allowed: true}));
  const settings = [{key: "t", label: "T", type: "text", value: "", description: ""}];
  for (const more of [{}, {status: "new"}, {status: "exited"}, {trusted: true}, {waiting: {version: 5, permissions: high}}]) {
    const card = web.run("cloudAppCard")({...APP, permissions: high, settings, ...more}, DESKTOPS);
    for (const item of card.querySelectorAll("button")) assert.ok(item.textContent.split(" ").length <= 3 && item.textContent.length <= 16, item.textContent);
  }
});

test("the logs of an app have a tab for its API calls and one for what it printed", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")(APP, DESKTOPS);
  web.reply(200, {history: [
    {time: 1766500000, action: "internet GET <b>api.example.com</b>", status: 200, count: 3},
    {time: 1766400000, action: "files.read list in photos", status: 400, count: 1}]});
  await button(card, "Logs").onclick();
  const body = web.$("#cloudAppLogsBody");
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "history", id: "a1"}));
  assert.match(body.textContent, /internet GET <b>api\.example\.com<\/b> ×3/);
  assert.match(body.textContent, /files\.read list in photos · failed/);
  assert.equal(body.querySelectorAll("b").length, 0);
  assert.equal(web.$("#cloudAppLogsApi").getAttribute("aria-selected"), "true");
  web.reply(200, {text: "started <i>", failed: ""});
  await web.$("#cloudAppLogsApp").onclick();
  assert.equal(JSON.stringify(web.sent[1].body), JSON.stringify({op: "logs", id: "a1"}));
  assert.match(body.textContent, /started <i>/);
  assert.doesNotMatch(body.textContent, /api\.example/);
  assert.equal(web.$("#cloudAppLogsApp").getAttribute("aria-selected"), "true");
});

test("a new app is started only after a person confirmed it", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")({...APP, status: "new"}, DESKTOPS);
  assert.equal(button(card, "Stop"), undefined);
  web.run("ask=async message=>{globalThis.asked=message;return false;}");
  await button(card, "Review").onclick();
  assert.match(web.run("asked"), /nobody has checked its code/);
  assert.equal(web.sent.length, 0);
});

test("a desktop is chosen for an app's functions, and its own is not offered", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")(APP, DESKTOPS);
  await button(card, "Access").onclick();
  const labels = web.$("#cloudAppDesktops").children;
  assert.deepEqual(labels.map(label => label.textContent), ["Other"]);
  labels[0].children[0].checked = true;
  web.reply(200, {id: "a1"});
  web.$("#cloudAppForm").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "callers", id: "a1", desktops: ["d1"]}));
});

test("deleting an app sends the name that was typed", async () => {
  const web = appPage();
  await button(web.run("cloudAppCard")(APP, DESKTOPS), "Delete").onclick();
  assert.match(web.$("#cloudAppNote").textContent, /data it has saved/);
  web.$("#cloudAppName").value = "wrong";
  web.reply(400, "Type the app's name");
  web.$("#cloudAppForm").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(web.sent[0].body.confirm, "wrong");
});

test("an app's own part of its card is text, and set apart from Allmachine's", () => {
  const card = appPage().run("cloudAppCard")({...APP, actions: [{id: "go", label: "Delete", confirm: ""}], said: {label: "Go", text: "<i>ok</i>"},
    card: {info: [{label: "Hall", value: "<a href=x>21</a>"}], status: "Fine", progress: 40, age: 130}}, DESKTOPS);
  const own = card.querySelector(".app-own");
  assert.match(own.textContent, /Hall<a href=x>21<\/a>Fine2 min ago/);
  assert.equal(own.querySelectorAll("a").length + own.querySelectorAll("i").length, 0);
  assert.equal(own.querySelector("progress").value, 40);
  // A button the app calls Delete is in its own part, not among the real ones.
  assert.ok(button(own, "Delete"));
  assert.equal(card.querySelector(".menu").querySelectorAll("button").filter(item => item.textContent === "Delete").length, 1);
});

test("a button of an app asks its question first", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")({...APP, actions: [{id: "go", label: "Measure", confirm: "Now?"}]}, DESKTOPS);
  web.run("ask=async message=>{globalThis.asked=message;return false;}");
  await button(card, "Measure").onclick();
  assert.equal(web.run("asked"), "<b>Board</b> asks: Now?");
  assert.equal(web.sent.length, 0);
  web.run("ask=async()=>true");
  web.reply(200, {said: "ok"});
  await button(card, "Measure").onclick();
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "action", id: "a1", action: "go"}));
});

test("settings are sent with their types, and a stored secret stays unless forgotten", async () => {
  const web = appPage();
  const settings = [
    {key: "every", label: "Minutes", type: "number", value: 5, description: ""},
    {key: "loud", label: "Loud", type: "switch", value: true, description: ""},
    {key: "token", label: "Token", type: "secret", value: "", stored: true, description: "From the sensor"},
  ];
  const open = () => button(web.run("cloudAppCard")({...APP, settings}, DESKTOPS), "Settings").onclick();
  const send = async () => {
    web.reply(200, {id: "a1"});
    web.$("#cloudAppForm").onsubmit({preventDefault() {}});
    await new Promise(resolve => setImmediate(resolve));
    return web.sent.filter(item => item.body?.op === "settings").at(-1).body.values;
  };
  await open();
  const inputs = web.$("#cloudAppFields").querySelectorAll("input");
  assert.equal(inputs[2].type, "password");
  inputs[0].value = "7";
  assert.equal(JSON.stringify(await send()), JSON.stringify({every: 7, loud: true, token: ""}));
  await open();
  web.$("#cloudAppFields").querySelectorAll("input")[3].checked = true;
  assert.equal((await send()).token, null);
});

test("an app is opened at its address, or the card says what is missing", () => {
  const web = appPage();
  const link = web.run("cloudAppCard")(APP, DESKTOPS).querySelector("a");
  assert.equal(link.href, "/api/app-open?id=a1");
  assert.equal(link.rel, "noopener noreferrer");
  const without = button(web.run("cloudAppCard")({...APP, url: ""}, DESKTOPS), "Open");
  assert.equal(without.disabled, true);
  assert.match(without.title, /APP_URL/);
});

const ASKED = [
  {key: "k1", use: "machines.read", brief: "See all machines.", means: "See the names of all machines.", reason: "<b>trust me</b>", high: false, allowed: true, new: false, optional: false, problem: ""},
  {key: "k2", use: "files.write", brief: "Change files.", means: "Create, change and delete files.", reason: "Needed", high: true, allowed: false, new: true, optional: true, problem: "There is no project x."},
];
const submit = async web => {
  web.$("#cloudAppForm").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
};

test("a permission shows its API name and a short description, and is never ticked by itself", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")({...APP, permissions: ASKED, wants: true}, DESKTOPS);
  assert.match(card.textContent, /Wants permission/);
  await button(card, "Permissions").onclick();
  const list = web.$("#cloudAppFields");
  assert.deepEqual(list.querySelectorAll("code").map(item => item.textContent), ["machines.read", "files.write"]);
  assert.match(list.textContent, /machines\.read.*See all machines\..*files\.write.*High risk.*New.*Change files\..*There is no project x/);
  // The full meaning and the app's own reason are one hover away.
  assert.doesNotMatch(list.textContent, /trust me|See the names/);
  assert.match(list.children[0].title, /See the names of all machines\. The app says: “<b>trust me<\/b>”/);
  assert.equal(list.querySelectorAll("b").length, 0);
  const boxes = list.querySelectorAll("input");
  assert.deepEqual(boxes.map(box => !!box.checked), [true, false]);
  // Its functions pass on what is allowed, so those who can call them are named.
  assert.match(web.$("#cloudAppNote").textContent, /Agents in Dev can call its functions/);
  boxes[1].checked = true;
  web.reply(200, {id: "a1"});
  await submit(web);
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "permissions", id: "a1", version: 2, allowed: ["k1", "k2"]}));
});

test("a new app that asks for something is started with what was ticked for that version", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")({...APP, status: "new", version: 1, permissions: ASKED.map(item => ({...item, allowed: false}))}, DESKTOPS);
  await button(card, "Review").onclick();
  assert.match(web.$("#cloudAppNote").textContent, /nobody has checked its code/);
  assert.equal(web.sent.length, 0);
  web.reply(200, {id: "a1"});
  await submit(web);
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "approve", id: "a1", version: 1, allowed: []}));
});

test("a version that waits is looked at by its number, or discarded", async () => {
  const web = appPage();
  const card = web.run("cloudAppCard")({...APP, permissions: ASKED, waiting: {version: 5, permissions: ASKED}}, DESKTOPS);
  assert.match(card.textContent, /Update waiting/);
  await button(card, "Review").onclick();
  assert.match(web.$("#cloudAppTitle").textContent, /Version 5/);
  web.reply(200, {id: "a1"});
  await submit(web);
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "approve", id: "a1", version: 5, allowed: ["k1"]}));
  assert.ok(button(card, "Discard"));
});

test("auto update is offered only with a high-risk permission, asked about, and shows its state", async () => {
  const web = appPage();
  const off = "Auto update: off", on = "Auto update: on";
  assert.equal(button(web.run("cloudAppCard")({...APP, permissions: ASKED}, DESKTOPS), off), undefined);
  const permissions = ASKED.map(item => ({...item, allowed: true}));
  const card = web.run("cloudAppCard")({...APP, permissions}, DESKTOPS);
  web.run("ask=async message=>{globalThis.asked=message;return false;}");
  await button(card, off).onclick();
  assert.match(web.run("asked"), /without anyone looking at it first/);
  assert.equal(web.sent.length, 0);
  web.reply(200, {id: "a1"});
  await button(web.run("cloudAppCard")({...APP, permissions, trusted: true}, DESKTOPS), on).onclick();
  assert.equal(JSON.stringify(web.sent[0].body), JSON.stringify({op: "trust", id: "a1", trusted: false}));
});

test("the settings to download use the names the host's layout reads", async () => {
  const web = page(...SCRIPTS);
  web.run('globalThis.saved=[];downloadFile=(name,text)=>saved.push(text)');
  const v = {bind_address: "127.0.0.1", lan_ip: "192.168.1.20", lan_port: 9443, project_gid: 1000};
  for (const single of [true, false]) {
    web.run("adminData=" + JSON.stringify({host: {single}, configuration: {network: {primary: "https://a.example"}}}));
    web.run("hostSettings(" + JSON.stringify(v) + ")");
  }
  const [now, before] = web.run("saved");
  assert.match(now, /^HTTPS_PORT=9443$/m);
  assert.match(now, /^PGID=1000$/m);
  assert.match(before, /^LAN_HTTPS_PORT=9443$/m);
  assert.match(before, /^PROJECT_GID=1000$/m);
});

test("port tunnels are on or off, as the server treats them", () => {
  const web = page(...SCRIPTS);
  assert.equal(web.run('tunnelChoice({tunnel_access:"operator"}).tunnel_access'), "admin");
  assert.equal(web.run('tunnelChoice({tunnel_access:"off"}).tunnel_access'), "off");
});

test("appearance tracks the chosen mode independently of the system colour scheme", () => {
  const web = page();
  const options = ["system", "light", "dark"].map(value => ({value}));
  web.document.querySelectorAll = selector => selector === "#theme input" ? options : [];
  web.run(`
    const media = {matches: true, addEventListener(kind, fn) { this.change = fn; }};
    matchMedia = () => media;
    window.addEventListener = (kind, fn) => window[kind] = fn;
    localStorage.setItem("allmachine-theme", "light");
  `);
  web.load("theme.js");
  web.document.listeners.DOMContentLoaded[0]();
  const check = (choice, theme) => {
    assert.deepEqual(options.filter(option => option.checked).map(option => option.value), [choice]);
    assert.equal(web.document.documentElement.dataset.theme, theme);
  };
  check("light", "light");
  web.$("#theme").listeners.change[0]({target: options[0]});
  assert.equal(web.run('localStorage.getItem("allmachine-theme")'), "system");
  check("system", "dark");
  web.run("media.matches = false; media.change()");
  check("system", "light");
  web.run('window.storage({key: "allmachine-theme", newValue: "dark"})');
  check("dark", "dark");
});

test("a machine's description is on its card as text, in full in the tooltip", () => {
  const web = page(...SCRIPTS);
  const machine = {id: "pc", name: "PC", online: true, mounted: true, work: true, projects: {}, on_demand: [], metrics: {}, system: {}, description: "Has <b>the</b> card.\nNot at night."};
  web.run("current=" + JSON.stringify({me: {role: "operator"}, machines: [machine, {...machine, id: "two", name: "Two", description: ""}], jobs: [], desktops: [], project_sources: {}}));
  web.run("draw()");
  const [described, plain] = web.$("#machines").children;
  const about = described.querySelector(".about");
  assert.equal(about.textContent, "Has <b>the</b> card. Not at night.");
  assert.equal(about.title, about.textContent);
  assert.equal(plain.querySelector(".about"), null);
});

test("chosen devices without a desktop that may use them are pointed out", () => {
  const web = page(...SCRIPTS);
  const show = (devices, desktops) => {
    web.run(`renderHome({connected:true,url:"http://a.example",name:"Home",error:"",devices:${JSON.stringify(devices)},desktops:${JSON.stringify(desktops)}},[{id:"main",name:"Agent desktop"}],true)`);
    return web.$("#homeMissing").hidden;
  };
  assert.equal(show({}, {}), true);
  assert.equal(show({"light.desk": "switch"}, {}), false);
  assert.equal(show({"light.desk": "switch"}, {main: "switch"}), true);
});

test("a chosen order of the home page holds every section once", () => {
  const web = page("app.js");
  const full = (chosen, usual) => [...web.run(`fullOrder(${JSON.stringify(chosen)}${usual ? "," + JSON.stringify(usual) : ""})`)];
  const usual = ["desktops", "apps", "machines", "storage", "projects", "agents", "active", "jobs"];
  assert.deepEqual(full([]), usual);
  assert.deepEqual(full([...usual].reverse()), [...usual].reverse());
  // One that is new to the server follows the one it usually follows.
  assert.deepEqual(full(["jobs", "machines", "desktops"]), ["jobs", "machines", "storage", "projects", "agents", "active", "desktops", "apps"]);
  assert.deepEqual(full(["jobs", "gone", "jobs"]), ["desktops", "apps", "machines", "storage", "projects", "agents", "active", "jobs"].filter(name => name !== "jobs").concat("jobs"));
  // Those switched off keep their place in the order from before.
  assert.deepEqual(full(["c", "a"], ["a", "b", "c"]), ["c", "a", "b"]);
  assert.deepEqual(full(["b", "c"], ["a", "b", "c"]), ["a", "b", "c"]);
});

test("the history of deployments shows each with its result, as plain text", async () => {
  const web = page("app.js");
  const past = [
    {started: 1000, finished: 1095, state: "rolled back", at: "Building the image", version: "0.50.0", commit: "a".repeat(40), change: "A <b>list</b>", by: "Agent desktop", backup: "backups/x"},
    {started: 900, state: "unknown", commit: "bbbbbbbb"},
  ];
  web.run("request=async()=>(" + JSON.stringify(past) + ")");
  await web.run("loadDeployments()");
  const [failed, older] = web.$("#deployList").children;
  for (const words of ["0.50.0", "A <b>list</b>", "aaaaaaa", "Agent desktop", "Rolled back", "1 min 35 s", "Stopped at: Building the image", "backups/x"])
    assert.ok(failed.textContent.includes(words), words);
  assert.ok(older.textContent.includes("Not recorded"));
  assert.ok(older.textContent.includes("bbbbbbb"));
  web.run("request=async()=>[]");
  await web.run("loadDeployments()");
  assert.equal(web.$("#deployList").children.length, 0);
  assert.equal(web.$("#deployEmpty").hidden, false);
});

test("agents are listed with what they do, and the message with who has seen it", () => {
  const web = page("app.js");
  const agent = {name: "claude", kind: "desktop", origin: "main", origin_name: "Agent desktop", session: "a1b2c3", project: "Allmachine", doing: "", running: [], last: null, seen: 1000, told: false};
  const now = 4000;
  const agents = [
    {...agent, told: true, running: [{program: "python", machine_name: "windows-dev", project: "Allmachine", since: 3880, why: "checking <b>jobs</b>"}]},
    {...agent, session: "ffff00", last: {program: "sh", machine_name: "pop-os-ws", until: 3640, status: "failed", why: ""}},
    {...agent, name: "codex", session: "", project: "", doing: "rewriting the docs"},
  ];
  const show = (state, admin) => web.run(`drawAgents(${JSON.stringify(state)},${admin})`);
  show({message: {id: 1, text: "Save <i>everything</i>", author: "Ana", time: 3940, until: 0}, agents, now}, true);
  const [first, second, third] = web.$("#agentsList").children.map(row => row.textContent);
  for (const words of ["claude #a1b2", "Agent desktop · Allmachine", "python on windows-dev, 2 min · “checking <b>jobs</b>”", "Has seen the message"])
    assert.ok(first.includes(words), words);
  assert.ok(second.includes("Last: sh on pop-os-ws, 6 min ago, failed"));
  assert.ok(second.includes("Has not seen it yet"));
  assert.ok(third.includes("“rewriting the docs”") && !third.includes("#"));
  assert.equal(web.$("#agentsSaid").textContent, "Save <i>everything</i>");
  assert.match(web.$("#agentsAbout").textContent, /From Ana, 1 min ago · seen by 1 of 3 agents/);
  // An administrator can write one while nobody is there; for others the section goes.
  show({message: null, agents: [], now}, true);
  assert.equal(web.$("#agentsSection").hidden, false);
  assert.equal(web.$("#agentsMessage").hidden, true);
  show({message: null, agents: [], now}, false);
  assert.equal(web.$("#agentsSection").hidden, true);
  show(null, true);
  assert.equal(web.$("#agentsSection").hidden, true);
});

test("a client's build is written out", () => {
  const web = page("app.js");
  for (const [version, shown] of [["0.31.0.1255", "0.31.0 build 1255"], ["0.31.0", "0.31.0"], ["", ""], [undefined, ""]])
    assert.equal(web.run(`clientLabel(${JSON.stringify(version)})`), shown);
});
