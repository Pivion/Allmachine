// A small stand-in for the browser, enough to load the dashboard's scripts
// and exercise their logic with Node's own test runner. No packages needed.
import {readFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import vm from "node:vm";

const WEB = fileURLToPath(new URL("../../allmachine/web/", import.meta.url));

export class Element {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.children = [];
    this.hidden = false;
    this.open = false;
    this.value = "";
    this.className = "";
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this.listeners = {};
    this.text = "";
    this.returnValue = "";
    // Form fields by name, made when first asked for.
    const fields = new Map();
    const field = name => {
      if (!fields.has(name)) fields.set(name, new Element("input"));
      return fields.get(name);
    };
    this.elements = new Proxy({namedItem: field, [Symbol.iterator]: () => fields.values()}, {
      get: (target, name) => (name in target || typeof name !== "string" ? target[name] : field(name)),
    });
    this.options = [];
    this.files = [];
    const names = new Set();
    this.classList = {
      add: (...list) => list.forEach(name => names.add(name)),
      remove: (...list) => list.forEach(name => names.delete(name)),
      toggle: (name, on) => {
        const want = on === undefined ? !names.has(name) : !!on;
        if (want) names.add(name);
        else names.delete(name);
        return want;
      },
      contains: name => names.has(name),
    };
  }
  get textContent() {
    return this.text + this.children.map(child => child.textContent).join("");
  }
  set textContent(value) {
    this.text = String(value ?? "");
    this.children = [];
  }
  append(...nodes) {
    for (const node of nodes) this.children.push(typeof node === "string" ? text(node) : node);
  }
  appendChild(node) {
    this.children.push(node);
    return node;
  }
  replaceChildren(...nodes) {
    this.text = "";
    this.children = [];
    this.append(...nodes);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
  }
  addEventListener(kind, handler) {
    (this.listeners[kind] ||= []).push(handler);
  }
  removeEventListener() {}
  // Finds a descendant by tag, .class or #id; enough for the scripts' own lookups.
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  querySelectorAll(selector) {
    const found = [];
    const walk = node => {
      for (const child of node.children) {
        if (matches(child, selector)) found.push(child);
        walk(child);
      }
    };
    walk(this);
    return found;
  }
  closest() {
    return null;
  }
  contains(node) {
    return node === this || this.children.some(child => child.contains(node));
  }
  // A select's own way of adding an option.
  add(node) {
    this.children.push(node);
    this.options.push(node);
  }
  focus() {}
  select() {}
  blur() {}
  remove() {}
  scrollIntoView() {}
  click() {
    if (this.onclick) return this.onclick({target: this, preventDefault() {}});
  }
  showModal() {
    this.open = true;
  }
  show() {
    this.open = true;
  }
  close(value) {
    if (!this.open) return;
    this.open = false;
    if (value !== undefined) this.returnValue = value;
    if (this.onclose) this.onclose();
  }
  reset() {}
  getBoundingClientRect() {
    return {top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0};
  }
}

function text(value) {
  const node = new Element("#text");
  node.text = value;
  return node;
}

function matches(node, selector) {
  return selector.split(",").some(part => {
    part = part.trim();
    if (part.startsWith(".")) return node.className.split(" ").includes(part.slice(1));
    if (part.startsWith("#")) return node.id === part.slice(1);
    return node.tagName === part.toUpperCase();
  });
}

// Opens a page: every #id the scripts ask for exists, timers are held until
// the test runs them, and fetch answers from the replies a test queues.
export function page(...scripts) {
  const known = new Map();
  const timers = [];
  const sent = [];
  const replies = [];
  let clock = 0;
  const document = new Element("document");
  document.hidden = false;
  document.documentElement = new Element("html");
  document.body = new Element("body");
  document.querySelector = selector => {
    if (!known.has(selector)) known.set(selector, new Element("div", selector.replace(/^#/, "")));
    return known.get(selector);
  };
  document.querySelectorAll = () => [];
  document.getElementById = id => document.querySelector("#" + id);
  document.createElement = tag => new Element(tag);
  document.createTextNode = text;
  const storage = new Map();
  const context = {
    document,
    console,
    URL,
    URLSearchParams,
    TextEncoder,
    TextDecoder,
    location: {protocol: "https:", hostname: "work.example.org", host: "work.example.org", origin: "https://work.example.org", search: "", pathname: "/", href: "https://work.example.org/", replace() {}, reload() {}},
    history: {replaceState() {}},
    navigator: {clipboard: {writeText: async () => {}}, userAgent: "test"},
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, String(value)), removeItem: key => storage.delete(key)},
    Option: class extends Element {
      constructor(label = "", value = label) {
        super("option");
        this.text = label;
        this.value = value;
      }
    },
    FormData: class {
      get() {
        return "";
      }
    },
    matchMedia: () => ({matches: false, addEventListener() {}}),
    addEventListener() {},
    setInterval: () => 0,
    clearInterval() {},
    setTimeout: (run, delay = 0) => {
      const id = timers.length + 1;
      timers.push({id, run, at: clock + delay});
      return id;
    },
    clearTimeout: id => {
      const found = timers.find(timer => timer.id === id);
      if (found) found.run = null;
    },
    fetch: async (url, options = {}) => {
      sent.push({url, body: options.body ? JSON.parse(options.body) : null});
      const reply = replies.shift() || {status: 200, body: {}};
      const body = reply.body;
      return {
        status: reply.status,
        ok: reply.status >= 200 && reply.status < 300,
        text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
        json: async () => body,
      };
    },
  };
  context.window = context;
  context.globalThis = context;
  vm.createContext(context);
  for (const name of scripts) {
    vm.runInContext(readFileSync(WEB + name, "utf8"), context, {filename: name});
  }
  return {
    document,
    sent,
    // Evaluates in the page, where the scripts' own names are in scope.
    run: source => vm.runInContext(source, context),
    $: selector => document.querySelector(selector),
    reply: (status, body = {}) => replies.push({status, body}),
    // Loads one more script, after replies for its first requests were queued.
    load: name => vm.runInContext(readFileSync(WEB + name, "utf8"), context, {filename: name}),
    // Moves the clock on and runs the timers that came due.
    wait(seconds) {
      clock += seconds * 1000;
      for (const timer of timers) {
        if (timer.run && timer.at <= clock) {
          const run = timer.run;
          timer.run = null;
          run();
        }
      }
    },
  };
}
