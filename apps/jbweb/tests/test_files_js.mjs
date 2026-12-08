// The Files page in the fake DOM: places, list with type icons and thumbnails, breadcrumbs, upload progress, read-only
// places without write actions, and USB drive actions (Home's Open files: test_home_js.mjs). Run: node --test apps/jbweb/tests/test_files_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "files", title: "Files", enabled: true, status: {} }, { id: "usbip", title: "USB passthrough", enabled: true, status: {} }];
const ROOTS = [{ id: "home", name: "Home (pi)", kind: "home", writable: true }, { id: "photos", name: "Camera photos", kind: "photos", writable: false },
  { id: "logs", name: "jbweb logs", kind: "logs", writable: false },
  { id: "usb-sda1", name: "USB-A: SanDisk 3.2Gen1 31 GB", kind: "usb", dev: "sda1", disk: "sda", socket: "USB-A", label: "ESD-USB",
    fstype: "vfat", mounted: true, writable: false, can_write: true }];
const LISTS = {
  "home:": { entries: [{ name: "Docs", dir: true, size: 0, mtime: 1764230000 }, { name: "cat.jpg", dir: false, size: 204800, mtime: 1764230000 },
    { name: "notes.txt", dir: false, size: 10, mtime: 1764230000 }], free: 2e9, writable: true },
  "home:Docs": { entries: [{ name: "Sub", dir: true, size: 0, mtime: 1764230000 }], free: 2e9, writable: true },
  "home:Docs/Sub": { entries: [], free: 2e9, writable: true },
  "photos:": { entries: [{ name: "2026-11-27", dir: true, size: 0, mtime: 1764230000 }, { name: "a.jpg", dir: false, size: 99, mtime: 1764230000 }], writable: false },
  "usb-sda1:": { entries: [{ name: "readme.txt", dir: false, size: 5, mtime: 1764230000 }], free: 1e9, writable: false },
};
const q = (path) => Object.fromEntries(path.split("?")[1].split("&").map((kv) => kv.split("=").map(decodeURIComponent)));

function page(extra = {}) {
  const lists = [], posts = [];
  const p = boot({ routes: Object.assign({ "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" }, "/api/modules": MODS,
    "/api/m/files/status": { roots: ROOTS, helper: true, upload_max_mb: 1, dav: true },
    "/api/m/files/list": (_b, path) => { const a = q(path); lists.push(a.root + ":" + a.path); return LISTS[a.root + ":" + a.path] || { status: 404, body: { err: "not found" } }; },
    "POST /api/m/files/delete": (b) => { posts.push(["delete", b]); return { ok: true }; },
    "POST /api/m/files/writable": (b) => { posts.push(["writable", b]); return { ok: true }; },
    "POST /api/m/files/eject": (b) => { posts.push(["eject", b]); return { ok: true }; } }, extra), scripts: ["files.js"] });
  return { p, lists, posts };
}
const pg = (p) => p.doc.getElementById("page");
const rowOf = (p, name) => pg(p).find((e) => e.attributes.class === "f-row" && e.find((x) => x.attributes.class === "t" && text(x) === name));

test("Files: places, the list with type icons and image thumbnails, folders open, sizes and free space", async () => {
  const { p, lists } = page();
  await settle();
  await p.go("#files");
  await settle();
  const sel = p.doc.getElementById("files-root");
  assert.deepEqual(sel.children.map(text), ["Home (pi)", "Camera photos (read-only)", "jbweb logs (read-only)", "USB-A: SanDisk 3.2Gen1 31 GB (read-only)"]);
  assert.deepEqual(lists, ["home:"]);
  const names = pg(p).all((e) => e.attributes.class === "t").map(text);
  assert.deepEqual(names, ["Docs", "cat.jpg", "notes.txt"]);
  const img = rowOf(p, "cat.jpg").find((e) => e.tagName === "IMG");
  assert.equal(img.getAttribute("src"), "/api/m/files/thumb?root=home&path=cat.jpg");
  assert.equal(rowOf(p, "notes.txt").find((e) => e.tagName === "IMG"), undefined);
  assert.match(text(rowOf(p, "cat.jpg")), /200 KB/);
  assert.match(text(pg(p)), /3 items · 1\.9 GB free/);
  assert.match(text(pg(p)), /File server \(WebDAV\): https:\/\/10\.77\.0\.1:8443\/dav\/home\/ · user jbweb/);
  assert.ok(p.timers.some((t) => t.ms === 10000), "the place list polls every 10 s");
});

test("Files: breadcrumbs walk down and back up", async () => {
  const { p, lists } = page();
  await settle();
  await p.go("#files");
  await settle();
  await rowOf(p, "Docs").find((e) => e.tagName === "BUTTON").click();
  await settle();
  await rowOf(p, "Sub").find((e) => e.tagName === "BUTTON").click();
  await settle();
  const crumbs = pg(p).find((e) => e.tagName === "NAV");
  assert.deepEqual(crumbs.children.map(text), ["Home (pi)", "Docs", "Sub"]);
  assert.equal(crumbs.children[2].getAttribute("aria-current"), "page");
  assert.equal(crumbs.children[2].tagName, "SPAN");
  await crumbs.children[1].click();
  await settle();
  await pg(p).find((e) => e.tagName === "NAV").children[0].click();
  await settle();
  assert.deepEqual(lists, ["home:", "home:Docs", "home:Docs/Sub", "home:Docs", "home:"]);
  assert.match(text(pg(p)), /Empty folder|3 items/);
});

test("Files: upload sends each file raw with the CSRF header and shows its progress; too big is refused here", async () => {
  const { p } = page();
  const xhrs = [];
  p.sandbox.XMLHttpRequest = class {
    constructor() { this.upload = {}; this.headers = {}; xhrs.push(this); }
    open(m, u) { this.method = m; this.url = u; }
    setRequestHeader(k, v) { this.headers[k] = v; }
    send(body) { this.body = body; }
  };
  await settle();
  await p.go("#files");
  await settle();
  await rowOf(p, "Docs").find((e) => e.tagName === "BUTTON").click();
  await settle();
  assert.ok(byText(pg(p), "button", "Upload"));
  assert.ok(byText(pg(p), "button", "New folder"));
  const input = pg(p).find((e) => e.tagName === "INPUT" && e.type === "file");
  input.files = [{ name: "big.iso", size: 5 * 1048576 }, { name: "a b.txt", size: 1000 }];
  input.dispatch("change");
  await settle();
  assert.equal(xhrs.length, 1, "the too-big file never goes out");
  const x = xhrs[0];
  assert.equal(x.method, "POST");
  assert.equal(x.url, "/api/m/files/upload?root=home&path=Docs&name=a%20b.txt");
  assert.equal(x.headers["X-JBW-CSRF"], "tok");
  assert.equal(x.body.name, "a b.txt");
  const bars = pg(p).all((e) => e.tagName === "PROGRESS");
  assert.equal(bars.length, 2);
  assert.match(text(bars[0].parentNode), /too big \(largest 1 MB\)/);
  x.upload.onprogress({ lengthComputable: true, loaded: 500, total: 1000 });
  assert.equal(bars[1].value, 50);
  assert.match(text(bars[1].parentNode), /a b\.txt · 1000 B.*50%/);
  assert.equal(byText(pg(p), "button", "Uploading…").disabled, true);
  x.status = 200; x.responseText = '{"ok":true}';
  x.onload();
  await settle();
  assert.match(text(p.doc.getElementById("toasts")), /1 file uploaded/);
});

test("Files: a read-only place has no Upload, New folder, Rename or Delete; downloads stay", async () => {
  const { p } = page();
  await settle();
  await p.go("#files");
  await settle();
  const sel = p.doc.getElementById("files-root");
  sel.value = "photos";
  await sel.dispatch("change");
  await settle();
  assert.equal(byText(pg(p), "button", "Upload"), undefined);
  assert.equal(byText(pg(p), "button", "New folder"), undefined);
  const r = rowOf(p, "a.jpg");
  assert.equal(byText(r, "button", "Rename"), undefined);
  assert.equal(byText(r, "button", "Delete"), undefined);
  assert.equal(byText(r, "a", "Download").getAttribute("href"), "/api/m/files/get?root=photos&path=a.jpg&dl=1");
  assert.equal(rowOf(p, "2026-11-27").find((e) => e.getAttribute("aria-label") === "Actions for 2026-11-27"), undefined);
  assert.match(text(pg(p)), /Read-only/);
});

test("Files: Delete asks first and posts the path; a USB drive offers Make writable and Eject behind confirms", async () => {
  const { p, posts } = page();
  await settle();
  await p.go("#files");
  await settle();
  byText(rowOf(p, "notes.txt"), "button", "Delete").click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(dlg), /Delete notes\.txt\? This can't be undone/);
  await byText(dlg, "button", "Delete").click();
  await settle();
  assert.deepEqual(posts, [["delete", { root: "home", path: "notes.txt" }]]);
  const sel = p.doc.getElementById("files-root");
  sel.value = "usb-sda1";
  await sel.dispatch("change");
  await settle();
  byText(pg(p), "button", "Make writable").click();
  await settle();
  const d2 = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(d2), /Make USB-A: SanDisk 3\.2Gen1 31 GB writable\?/);
  await byText(d2, "button", "Make writable").click();
  await settle();
  byText(pg(p), "button", "Eject").click();
  await settle();
  await byText(p.doc.body.find((e) => e.tagName === "DIALOG" && e.open), "button", "Eject").click();
  await settle();
  assert.deepEqual(posts.slice(1), [["writable", { root: "usb-sda1" }], ["eject", { root: "usb-sda1" }]]);
});

