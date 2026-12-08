// A small fake DOM for running static/app.js and pages in node:vm. Only what the kit and pages use.
import vm from "node:vm";
import fs from "node:fs";

class ClassList {
  constructor(el) { this.el = el; }
  get set() { return new Set((this.el.attributes.class || "").split(/\s+/).filter(Boolean)); }
  write(s) { this.el.attributes.class = [...s].join(" "); }
  add(...c) { const s = this.set; c.forEach((x) => s.add(x)); this.write(s); }
  remove(...c) { const s = this.set; c.forEach((x) => s.delete(x)); this.write(s); }
  toggle(c, on) { const s = this.set; const v = on === undefined ? !s.has(c) : !!on; if (v) s.add(c); else s.delete(c); this.write(s); return v; }
  contains(c) { return this.set.has(c); }
}

export class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.attributes = {}; this.listeners = {};
    this.parentNode = null; this._text = ""; this.value = ""; this.checked = false; this.disabled = false; this.open = false;
    this.classList = new ClassList(this); this.style = {};
  }
  get className() { return this.attributes.class || ""; }
  set className(v) { this.attributes.class = v; }
  get id() { return this.attributes.id || ""; }
  set id(v) { this.attributes.id = v; }
  get type() { return this.attributes.type || ""; }
  set type(v) { this.attributes.type = v; }
  get href() { return this.attributes.href || ""; }
  set href(v) { this.attributes.href = v; }
  get hidden() { return "hidden" in this.attributes; }
  set hidden(v) { if (v) this.attributes.hidden = ""; else delete this.attributes.hidden; }
  get textContent() { return this.tagName === "#TEXT" ? this._text : this.children.map((c) => c.textContent).join(""); }
  set textContent(v) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    if (v !== "" && v != null) this._add(this.ownerDocument.createTextNode(String(v)));
  }
  _add(c, at) {
    if (typeof c === "string" || typeof c === "number") c = this.ownerDocument.createTextNode(String(c));
    if (c.parentNode) c.remove();
    c.parentNode = this;
    if (at === undefined) this.children.push(c); else this.children.splice(at, 0, c);
  }
  append(...k) { for (const c of k) this._add(c); }
  appendChild(c) { this._add(c); return c; }
  prepend(...k) { k.reverse().forEach((c) => this._add(c, 0)); }
  replaceChildren(...k) { this.textContent = ""; this.append(...k); }
  remove() { if (this.parentNode) { const p = this.parentNode; p.children = p.children.filter((c) => c !== this); this.parentNode = null; } }
  after(...k) { const p = this.parentNode; if (!p) return; let i = p.children.indexOf(this) + 1; for (const c of k) { p._add(c, i); i = p.children.indexOf(c) + 1; } }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
  removeAttribute(k) { delete this.attributes[k]; }
  hasAttribute(k) { return k in this.attributes; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter((x) => x !== f); }
  dispatch(t, ev = {}) {
    const e = Object.assign({ type: t, target: this, currentTarget: this, preventDefault() { this.defaultPrevented = true; } }, ev);
    return Promise.all((this.listeners[t] || []).map((f) => f(e)));
  }
  click() { return this.dispatch("click"); }
  focus() { this.ownerDocument.activeElement = this; }
  showModal() { this.open = true; }
  close() { if (this.open) { this.open = false; this.dispatch("close"); } }
  contains(x) { for (; x; x = x.parentNode) if (x === this) return true; return false; }
  // a 2D context that records every call as [name, ...args] in .calls (property sets like fillStyle just stick)
  getContext() {
    if (!this._ctx) {
      const t = { calls: [], createImageData: () => ({ data: [] }) };
      this._ctx = new Proxy(t, { get: (o, k) => (k in o ? o[k] : (...a) => { o.calls.push([k, ...a]); }) });
    }
    return this._ctx;
  }
  get width() { return Number(this.attributes.width || 300); }
  set width(v) { this.attributes.width = String(v); }
  get height() { return Number(this.attributes.height || 150); }
  set height(v) { this.attributes.height = String(v); }
  // test helpers
  all(pred) { const out = []; const walk = (e) => { for (const c of e.children) { if (pred(c)) out.push(c); walk(c); } }; walk(this); return out; }
  find(pred) { return this.all(pred)[0]; }
}

export function makeDocument() {
  const doc = { activeElement: null, listeners: {}, visibilityState: "visible", adoptedStyleSheets: [] };
  doc.createElement = (t) => new El(t, doc);
  doc.createElementNS = (_ns, t) => new El(t, doc);
  doc.createTextNode = (s) => { const e = new El("#text", doc); e._text = s; return e; };
  doc.body = new El("body", doc);
  doc.head = new El("head", doc);
  const ids = {};
  doc.getElementById = (id) => doc.body.find((e) => e.id === id) || ids[id] || null;
  doc.addEventListener = (t, f) => { (doc.listeners[t] = doc.listeners[t] || []).push(f); };
  doc.removeEventListener = () => {};
  return doc;
}

// the index.html skeleton the shell expects, built with the fake DOM
export function skeleton(doc) {
  const mk = (tag, id, kids = []) => { const e = doc.createElement(tag); if (id) e.id = id; e.append(...kids); return e; };
  const form = mk("form", "login-form", [mk("input", "password"), mk("button", "login-btn"), mk("p", "login-msg")]);
  doc.body.append(mk("div", "app", [mk("header", "top", [mk("div", "dev"), mk("div", "devsub"), mk("a", "fw"), mk("span", "via"), mk("span", "battery"), mk("button", "menu")]),
    mk("nav", "nav"), mk("main", "main", [mk("section", "login", [mk("p", "login-via"), mk("p", "login-secure", [mk("a", "login-secure-link")]), form]), mk("div", "page")]),
    mk("footer", "ver"), mk("div", "toasts")]));
}

// Runs app.js (and more scripts) in a sandbox. fetch(path, opts) -> {status, body} answers the page's requests.
export function boot({ routes = {}, hash = "", scripts = [], secure = true } = {}) {
  const doc = makeDocument();
  skeleton(doc);
  const calls = [], timers = [];
  const fetch = async (path, opts = {}) => {
    calls.push({ path, opts });
    const key = (opts.method || "GET") + " " + path;
    let r = routes[key] || routes[path.split("?")[0]] || routes[key.split("?")[0]];
    if (typeof r === "function") r = await r(opts.body ? JSON.parse(opts.body) : undefined, path);
    if (r === undefined) r = { status: 404, body: { err: "not found" } };
    if (r && r.then) r = await r;
    const status = r.status || 200, body = r.body === undefined ? r : r.body;
    return { ok: status < 400, status, json: async () => body };
  };
  class EventSource { constructor(u) { this.url = u; this.l = {}; sandbox.sse = this; } addEventListener(n, f) { (this.l[n] = this.l[n] || []).push(f); }
    removeEventListener() {} close() {} emit(n, d) { for (const f of this.l[n] || []) f({ data: JSON.stringify(d) }); } }
  const winL = {};
  const sandbox = {
    document: doc, fetch, EventSource, AbortController, console, URL, Promise, JSON, Math, Date, Object, Array, String, Number, RegExp, Set, Map,
    location: { hash, hostname: "10.77.0.1", host: "10.77.0.1:8780", protocol: secure ? "https:" : "http:" },
    setTimeout: (f, ms) => { timers.push({ f, ms }); return timers.length; }, clearTimeout: (i) => { if (timers[i - 1]) timers[i - 1].f = () => {}; },
    setInterval: () => 0, clearInterval: () => {},
    addEventListener: (t, f) => { winL[t] = f; }, isSecureContext: secure, scrollTo() {},
    copied: [], navigator: { clipboard: { writeText: async (t) => { sandbox.copied.push(t); } } },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  for (const f of ["home.js", "app.js", ...scripts]) vm.runInContext(fs.readFileSync(new URL("../static/" + f, import.meta.url), "utf8"), sandbox);
  const go = async (h) => { sandbox.location.hash = h; await winL.hashchange(); await settle(); };
  return { doc, sandbox, calls, timers, go, jbw: sandbox.jbw };
}

export const settle = async (n = 20) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };
export const text = (e) => e.textContent.replace(/\s+/g, " ").trim();
export const byText = (root, tag, t) => root.find((e) => e.tagName === tag.toUpperCase() && text(e) === t);
