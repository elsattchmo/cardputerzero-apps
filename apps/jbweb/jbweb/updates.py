"""App updates from GitHub releases: the release client and the offer planner (no I/O beyond GitHub and dpkg-query).

Public debs come from the releases of PUBLIC_REPO, tag "<pkg>-v<version>", asset "<pkg>_<version>_<arch|all>.deb",
and a "SHA256SUMS" asset on every release. Add-on debs ("<pkg>-private") come from a separate releases-only repo (a
setting, read with a token), tag "<pkg>-private-v<version>". A base whose add-on is installed is offered only together
with the add-on of the same version, so one apt run installs both.

The token goes only to the API host, as "Authorization: Bearer", in a header urllib never copies on a redirect; the
redirect handler also strips it from any redirect that leaves the API host (asset downloads 302 to another host). Errors
are UpdateError(kind) with fixed texts: never a URL, a header or the token.
"""
import functools
import http.client
import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PUBLIC_REPO = "elsattchmo/cardputerzero-apps"
API = "https://api.github.com"
TIMEOUT = 30                     # s, per blocking read
DEADLINE = 120                   # s, for a whole request (connect, redirects, body)
APPS = ("jumpbox", "lanprobe", "jbweb", "cydscreen", "terminal")   # the only packages ever offered (the helper's list)
RELEASES_MAX = 4 << 20           # one page of 50 releases, bodies included
SUMS_MAX = 64 << 10
SUMS = "SHA256SUMS"
UA = "jbweb-updates"
ADDON = "-private"
KINDS = {"offline": "no connection to GitHub", "rate_limited": "GitHub rate limit",
         "token_rejected": "token rejected or expired", "not_found": "not found on GitHub",
         "bad_reply": "unexpected reply from GitHub"}

_REPO = re.compile(r"^([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)$", re.ASCII)
_ASSET = re.compile(r"^[A-Za-z0-9+~_-][A-Za-z0-9.+~_-]*$", re.ASCII)
_VER = re.compile(r"^(?:\d+:)?\d[A-Za-z0-9.+~-]*$", re.ASCII)
_PKG = re.compile(r"^[a-z0-9][a-z0-9.+-]+$", re.ASCII)
_SUM = re.compile(r"^([0-9A-Fa-f]{64}) [ *]([^/\\\s][^/\\]*)$", re.ASCII)
_ASSET_PATH = re.compile(r"/releases/assets/\d+$", re.ASCII)
_INSTALLABLE = re.compile(r"^[a-z0-9._-]+$", re.ASCII)   # what jbweb's valid_name and the helper's debname accept
_NUM = re.compile(r"^[0-9]{1,15}$", re.ASCII)   # a header number we believe (longer: absurd, or int() refuses it)
_EXPIRY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?(?: (?:UTC|[+-][0-9]{4}))?$", re.ASCII)
REPO_MAX = 256 << 10


class UpdateError(Exception):
    """kind: offline | rate_limited | token_rejected | not_found | bad_reply. reset: when a rate limit ends (epoch s)."""

    def __init__(self, kind, why=None, reset=None):
        if kind not in KINDS:
            raise ValueError(kind)
        self.kind, self.reset = kind, reset
        text = why or KINDS[kind]
        if reset:
            try:
                text += ", resets %s UTC" % time.strftime("%Y-%m-%d %H:%M", time.gmtime(reset))
            except (OverflowError, ValueError, OSError, TypeError):
                pass
        super().__init__(text)

    def __repr__(self):
        return "UpdateError(%r, %r)" % (self.kind, str(self))


# ---------------------------------------------------------------------------------------------------- versions

def _digit(c):
    return "0" <= c <= "9"


def _order(c):
    if _digit(c):
        return 0
    if "a" <= c <= "z" or "A" <= c <= "Z":
        return ord(c)
    if c == "~":
        return -1
    return ord(c) + 256 if c else 0


def _verrevcmp(a, b):
    """dpkg's verrevcmp: alternating non-digit runs (~ sorts before everything, even the end) and numeric runs."""
    i = j = 0
    while i < len(a) or j < len(b):
        first = 0
        while (i < len(a) and not _digit(a[i])) or (j < len(b) and not _digit(b[j])):
            ac = _order(a[i]) if i < len(a) else 0
            bc = _order(b[j]) if j < len(b) else 0
            if ac != bc:
                return ac - bc
            i, j = i + 1, j + 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and _digit(a[i]) and j < len(b) and _digit(b[j]):
            if not first:
                first = ord(a[i]) - ord(b[j])
            i, j = i + 1, j + 1
        if i < len(a) and _digit(a[i]):
            return 1
        if j < len(b) and _digit(b[j]):
            return -1
        if first:
            return first
    return 0


def _split(v):
    epoch, _, rest = v.partition(":") if ":" in v else ("0", "", v)
    up, _, rev = rest.rpartition("-") if "-" in rest else (rest, "", "")
    return (int(epoch) if _NUM.match(epoch) else 0), up, rev


def debver_cmp(a, b):
    """-1, 0 or 1 in Debian's version order (epoch, upstream, revision; '~' before anything)."""
    ea, ua, ra = _split(a)
    eb, ub, rb = _split(b)
    r = (ea > eb) - (ea < eb) or _verrevcmp(ua, ub) or _verrevcmp(ra, rb)
    return (r > 0) - (r < 0)


def parse_sums(text):
    """sha256sum output -> {file: lowercase hex}. Bad lines and paths are ignored."""
    out, conflict = {}, set()
    for line in text.splitlines():
        m = _SUM.match(line.rstrip("\r"))
        if m and _ASSET.match(m.group(2)):
            name, h = m.group(2), m.group(1).lower()
            if out.get(name, h) != h:
                conflict.add(name)     # listed twice with different hashes: trust neither
            out[name] = h
    return {k: v for k, v in out.items() if k not in conflict}


# ---------------------------------------------------------------------------------------------------- GitHub

class _Watch:
    """One deadline for a whole request: every socket the request opens (redirects and proxy tunnels included) is
    registered, and when the time is up a timer shuts them all down, so a server dribbling a TLS handshake, a status
    line, headers or a chain of redirects can't hold the call past it. A dup of each socket is kept (TLS detaches the
    original), and closed with the watch."""

    def __init__(self, end):
        self.end, self.fired, self.socks = end, False, []
        self.lock = threading.Lock()
        self.timer = threading.Timer(max(0.0, end - time.monotonic()), self._fire)
        self.timer.daemon = True
        self.timer.start()

    def add(self, sock):
        try:
            d = sock.dup()
        except OSError:
            return
        with self.lock:
            self.socks.append(d)
            fired = self.fired
        if fired:
            _shut(d)

    def left(self):
        return self.end - time.monotonic()

    def _fire(self):
        with self.lock:
            self.fired = True
            socks = list(self.socks)
        for d in socks:
            _shut(d)

    def close(self):
        self.timer.cancel()
        self.timer.join()
        with self.lock:
            socks, self.socks = self.socks, []
        for d in socks:
            try:
                d.close()
            except OSError:
                pass


def _shut(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Watched:
    """A connection whose sockets join the request's watch."""

    def __init__(self, *a, watch=None, **kw):
        super().__init__(*a, **kw)
        if watch is not None:
            make = self._create_connection

            def create(*ca, **ckw):
                sock = make(*ca, **ckw)
                watch.add(sock)
                return sock
            self._create_connection = create


class _HTTPConn(_Watched, http.client.HTTPConnection):
    pass


class _HTTPSConn(_Watched, http.client.HTTPSConnection):
    pass


def _conn(cls, req):
    watch = getattr(req, "_jbweb_watch", None)
    return lambda *a, **kw: cls(*a, watch=watch, **kw)


class _HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_conn(_HTTPConn, req), req)


class _HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_conn(_HTTPSConn, req), req, context=self._context)


class _Redirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects, but never https -> http, and the token only ever goes to the API host."""

    def __init__(self, gh):
        self.gh = gh

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(req.full_url).scheme == "https" and urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(req.full_url, code, "redirect to plain http refused", headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            watch = getattr(req, "_jbweb_watch", None)
            if watch is not None:
                new._jbweb_watch = watch
                new.timeout = max(0.01, min(TIMEOUT, watch.left()))
            for d in (new.headers, new.unredirected_hdrs):
                for k in [k for k in d if k.lower() == "authorization"]:
                    del d[k]
            self.gh._auth(new)
        return new


class GitHub:
    def __init__(self, token=None, opener=None, api=API, proxies=None):
        """proxies: None uses the environment's (urllib's default); {} for none (tests on local servers)."""
        self.api = api.rstrip("/")
        self._api = urllib.parse.urlsplit(self.api)
        self._token = token or None
        if opener is None:
            handlers = [_Redirect(self), _HTTP(), _HTTPS()]
            if proxies is not None:
                handlers.append(urllib.request.ProxyHandler(proxies))
            opener = urllib.request.build_opener(*handlers)
        self._opener = opener

    def __repr__(self):
        return "GitHub(%s, %s)" % (self._api.netloc, "token set" if self._token else "anonymous")

    __str__ = __repr__

    @property
    def has_token(self):
        return self._token is not None

    def _to_api(self, url):
        u = urllib.parse.urlsplit(url)
        return u.scheme == self._api.scheme and u.netloc.lower() == self._api.netloc.lower()

    def _auth(self, req):
        """The token as a header urllib's redirects never copy, and only for the API host."""
        if self._token and self._to_api(req.full_url):
            req.add_unredirected_header("Authorization", "Bearer " + self._token)
            return True
        return False

    def _get(self, url, max_bytes, deadline=DEADLINE, headers=None):
        """The body; headers (a list), when given, gets the reply's headers appended."""
        end = time.monotonic() + deadline
        to_api = self._to_api(url)
        path = urllib.parse.urlsplit(url).path
        accept = ("application/octet-stream" if _ASSET_PATH.search(path) else "application/vnd.github+json") if to_api else "*/*"
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        if to_api:
            req.add_header("X-GitHub-Api-Version", "2022-11-28")
        sent = self._auth(req)
        watch = _Watch(end)
        req._jbweb_watch = watch
        try:
            return self._run(req, url, sent, max_bytes, end, headers, watch)
        finally:
            watch.close()      # cancels the timer and closes the dups: nothing outlives the call

    def _run(self, req, url, sent, max_bytes, end, headers, watch):
        def slow():
            return watch.fired or time.monotonic() >= end
        err = None
        try:
            resp = self._opener.open(req, timeout=max(0.01, min(TIMEOUT, end - time.monotonic())))
        except urllib.error.HTTPError as e:
            err = _http_error(e, sent and self._to_api(e.geturl() or url))   # the final URL: after any redirect
            e.close()
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
            err = UpdateError("offline", "download too slow" if slow() else None)
        if err is not None:      # raised outside the except: no chained exception carries the URL along
            raise err
        try:
            with resp:
                if headers is not None:
                    headers.append(resp.headers)
                body = _read(resp, max_bytes, end)
            if not watch.fired:
                return body
            err = UpdateError("offline", "download too slow")     # cut by the watch: maybe short
        except UpdateError as e:
            err = UpdateError("offline", "download too slow") if slow() and e.kind == "offline" else UpdateError(e.kind, str(e))
        except (OSError, http.client.HTTPException, ValueError):
            err = UpdateError("offline", "download too slow" if slow() else "download cut short")
        raise err

    def fetch(self, url, max_bytes, deadline=DEADLINE):
        """The body of url as bytes, at most max_bytes (else bad_reply). Each read times out after TIMEOUT s, and the
        whole request after deadline s (offline, "download too slow")."""
        return self._get(url, max_bytes, deadline)

    def releases(self, repo, deadline=DEADLINE):
        """One page (50) of repo's releases, newest first, drafts and prereleases skipped:
        [{tag, name, body, assets: {name: {"download": browser URL or None, "api": API asset URL or None}}}]."""
        _repo(repo)
        raw = self._get("%s/repos/%s/releases?per_page=50" % (self.api, repo), RELEASES_MAX, deadline)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise UpdateError("bad_reply")
        out = []
        for r in data:
            tag = r.get("tag_name")
            raw_assets = r.get("assets") if r.get("assets") is not None else []
            if r.get("draft") or r.get("prerelease") or not isinstance(tag, str) or not isinstance(raw_assets, list):
                continue
            assets = {}
            for a in raw_assets:
                if not isinstance(a, dict) or not isinstance(a.get("name"), str) or not _ASSET.match(a["name"]):
                    continue
                api, dl = a.get("url"), a.get("browser_download_url")
                assets[a["name"]] = {"download": dl if isinstance(dl, str) and dl.startswith("https://") else None,
                                     "api": api if isinstance(api, str) and api.startswith(self.api + "/") else None}
            out.append({"tag": tag, "name": r.get("name") if isinstance(r.get("name"), str) else "",
                        "body": r.get("body") if isinstance(r.get("body"), str) else "", "assets": assets})
        return out

    def check_repo(self, repo, deadline=DEADLINE):
        """One GET /repos/<repo>, to test the token on the add-ons repo: the token's expiry as GitHub gives it in
        github-authentication-token-expiration ("2027-03-01 00:00:00 UTC"), or None (no expiry, or an odd value).
        Raises UpdateError: token_rejected (401), not_found (no such repo, or the token can't see it), ..."""
        _repo(repo)
        got = []
        raw = self._get("%s/repos/%s" % (self.api, repo), REPO_MAX, deadline, headers=got)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise UpdateError("bad_reply")
        v = got[0].get("github-authentication-token-expiration") if got and got[0] is not None else None
        v = v.strip() if isinstance(v, str) else ""
        return v if _EXPIRY.match(v) else None

    def sums(self, release, private=False, deadline=DEADLINE):
        """The release's SHA256SUMS as {file: hex}, or None when it has none."""
        url = _url(release, SUMS, private)
        if url is None:
            return None
        return parse_sums(self.fetch(url, SUMS_MAX, deadline).decode("utf-8", "replace"))


def valid_repo(repo):
    """owner/name of [A-Za-z0-9._-], neither part . or .."""
    m = _REPO.match(repo) if isinstance(repo, str) else None
    return bool(m) and not {m.group(1), m.group(2)} & {".", ".."}


def _repo(repo):
    if not valid_repo(repo):
        raise ValueError("repo must be owner/name")


def _sock(resp):
    """The socket under a urllib response (None for a fake), to bound each read by the time left."""
    s = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    return s if hasattr(s, "settimeout") else None


def _read(resp, max_bytes, end):
    cl = resp.headers.get("Content-Length") if resp.headers is not None else None
    cl = cl.strip() if isinstance(cl, str) else ""
    if cl.isascii() and cl.isdigit() and not _NUM.match(cl):
        raise UpdateError("bad_reply", "download over %d bytes" % max_bytes)    # absurdly long
    cl = int(cl) if _NUM.match(cl) else None
    if cl is not None and cl > max_bytes:
        raise UpdateError("bad_reply", "download over %d bytes" % max_bytes)
    sock, read = _sock(resp), getattr(resp, "read1", None) or resp.read   # read1: returns what has arrived
    buf = bytearray()
    while cl is None or len(buf) < cl:
        left = end - time.monotonic()
        if left <= 0:
            raise UpdateError("offline", "download too slow")
        if sock is not None:
            try:
                sock.settimeout(min(TIMEOUT, left))
            except OSError:
                pass
        chunk = read(min(1 << 16, max_bytes + 1 - len(buf)))
        if not chunk:
            break
        buf += chunk
        if len(buf) > max_bytes:
            raise UpdateError("bad_reply", "download over %d bytes" % max_bytes)
    if cl is not None and len(buf) != cl:
        raise UpdateError("offline", "download cut short")
    return bytes(buf)


def _num(v):
    v = v.strip() if isinstance(v, str) else ""
    return int(v) if _NUM.match(v) else None


def _http_error(e, token_api):
    """token_api: the token was sent and the error came from the API host (not a download host after a redirect)."""
    h = e.headers if e.headers is not None else {}
    code = e.code if isinstance(e.code, int) else 0
    if code == 401:
        return UpdateError("token_rejected") if token_api else UpdateError("bad_reply", "GitHub refused (401)")
    if code in (403, 429):
        rem, reset, after = h.get("x-ratelimit-remaining"), _num(h.get("x-ratelimit-reset")), _num(h.get("retry-after"))
        if code == 429 or rem == "0" or h.get("retry-after"):
            now = int(time.time())
            if rem == "0" and reset is not None and reset <= now + 86400:     # beyond a day: not believed
                return UpdateError("rate_limited", reset=reset)
            if after is not None and after <= 86400:
                return UpdateError("rate_limited", reset=now + after)
            return UpdateError("rate_limited")
        return UpdateError("token_rejected") if token_api else UpdateError("bad_reply", "GitHub refused (403)")
    if code == 404:
        return UpdateError("not_found")
    return UpdateError("bad_reply", "GitHub replied %d" % code if 100 <= code <= 999 else None)


# ---------------------------------------------------------------------------------------------------- plan

def _url(release, name, private):
    """Where to download an asset: an add-on (private repo) only through the API asset URL with the token; a public
    one through its browser URL, anonymously (not counted against the API rate limit)."""
    a = (release.get("assets") or {}).get(name)
    if not a:
        return None
    return a.get("api") if private else (a.get("download") or a.get("api"))


def _deb(pkg, ver, release, arch, private):
    """The asset name of pkg's deb in release for this arch, or None."""
    up = ver.split(":", 1)[1] if ":" in ver else ver
    for a in (arch, "all"):
        name = "%s_%s_%s.deb" % (pkg, up, a)
        if _url(release, name, private):
            return name
    return None


def _candidates(pkg, releases, arch, private):
    """[(version, release, asset)] of pkg's releases that carry a deb for this arch."""
    out, prefix = [], pkg + "-v"
    for r in releases or ():
        tag = r.get("tag") or ""
        if not tag.startswith(prefix):
            continue
        ver = tag[len(prefix):]
        if not _VER.match(ver):
            continue
        asset = _deb(pkg, ver, r, arch, private)
        if asset:
            out.append((ver, r, asset))
    return out


def _sha(release, asset, private, load):
    if "sums" not in release and load is not None:
        release["sums"] = load(release, private)
    sums = release.get("sums") or {}
    return sums.get(asset)


def _changes(body):
    for line in (body or "").splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return ""


def plan(installed, public, addons, device_arch, load=None):
    """Offers for the installed bases (sorted by package):
    {pkg, current, new, changes (first line of the release notes), note (None when offered; else "no checksums: not
     offered", "waiting for the add-on build", "needs the add-on token" or "release name not installable"),
     items: [(pkg, ver, asset name, download URL, sha256 hex)] (base first; [] when not offered)}.

    installed: {pkg: (version, arch)}; public, addons: releases() lists (addons None = no token). A release's "sums" key
    holds its SHA256SUMS as parsed (None: it has none); when missing, load(release, private) is asked once and the
    result kept in the release, so a later plan() over the same lists needs no network."""
    offers = []
    for pkg in sorted(installed):
        if pkg not in APPS:      # only the apps (their add-ons are paired below, never offered alone)
            continue
        cur = installed[pkg][0]
        newer = [c for c in _candidates(pkg, public, device_arch, False) if debver_cmp(c[0], cur) > 0]
        if not newer:
            continue
        ver, rel, asset = max(newer, key=functools.cmp_to_key(lambda x, y: debver_cmp(x[0], y[0])))
        offer = {"pkg": pkg, "current": cur, "new": ver, "changes": _changes(rel.get("body")), "items": [], "note": None}
        offers.append(offer)
        if not _INSTALLABLE.match(asset):     # e.g. a version with + or ~: the upload dir and the helper refuse it
            offer["note"] = "release name not installable"
            continue
        sha = _sha(rel, asset, False, load)
        if not sha:
            offer["note"] = "no checksums: not offered"
            continue
        items = [(pkg, ver, asset, _url(rel, asset, False), sha)]
        addon = pkg + ADDON
        if addon in installed:
            if addons is None:
                offer["note"] = "needs the add-on token"
                continue
            match = [c for c in _candidates(addon, addons, device_arch, True) if c[0] == ver]
            if not match:
                offer["note"] = "waiting for the add-on build"
                continue
            _, arel, aasset = match[0]
            if not _INSTALLABLE.match(aasset):
                offer["note"] = "release name not installable"
                continue
            asha = _sha(arel, aasset, True, load)
            if not asha:
                offer["note"] = "no checksums: not offered"
                continue
            items.append((addon, ver, aasset, _url(arel, aasset, True), asha))
        offer["items"] = items
    return offers


def check(gh, installed_pkgs, device_arch, addons_repo=None, public_repo=PUBLIC_REPO):
    """Read the releases (the add-ons repo only with a token) and plan: (offers, public, addons). The release lists come
    back with the sums that were needed, for a re-plan at install time. Raises UpdateError."""
    if gh.has_token and not addons_repo:
        raise ValueError("addons_repo is needed with a token")
    public = gh.releases(public_repo)
    addons = gh.releases(addons_repo) if gh.has_token else None

    def load(release, private):     # a release whose sums are missing or odd is just not offered
        err = None
        try:
            return gh.sums(release, private)
        except UpdateError as e:
            if e.kind in ("offline", "rate_limited"):   # the check itself failed: retried as a whole later
                err = e
        if err is not None:
            raise err
        return None
    return plan(installed_pkgs, public, addons, device_arch, load=load), public, addons


# ---------------------------------------------------------------------------------------------------- dpkg

def _dpkg_query(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=30).stdout


def installed(run=None):
    """{pkg: (version, arch)} of the packages dpkg knows as present (any state but not-installed and config-files)."""
    argv = ["dpkg-query", "-W", "-f", "${Package} ${Version} ${Architecture} ${db:Status-Status}\n"]
    try:
        out = (run or _dpkg_query)(argv)
    except (OSError, subprocess.SubprocessError):
        return {}
    pkgs = {}
    for line in (out or "").splitlines():
        f = line.split()
        if len(f) != 4 or not _PKG.match(f[0]) or f[3] in ("not-installed", "config-files"):
            continue
        pkgs[f[0]] = (f[1], f[2])
    return pkgs
