"""The GL852G hub's ports as cp0's sockets: the same table as jumpboxd's usb_map (apps/jumpbox/src/daemon/links.c).
Keep the two in step; only hub port 1 (the SR9900A Ethernet) is verified on the device."""
import os
import re

HUB = "1-1"                     # the internal GL852G hub
SOCKETS = {"1-1.1": "Ethernet", "1-1.2": "USB-A", "1-1.3": "USB-C 1", "1-1.4": "Cap"}


def socket_of(text):
    """The socket a USB bus id or sysfs path is on ("1-1.2", "1-1.2.3" behind a user hub, or a path holding
    "/1-1.2/"), else "USB"."""
    for busid, label in SOCKETS.items():
        if re.search(r"(^|/)%s([./:]|$)" % re.escape(busid), text):
            return label
    return "USB"


DEV_RE = re.compile(r"sd[a-z][0-9]*")   # a USB drive or its partition; never mmcblk (the SD card)
_BUSID = re.compile(r"[0-9]+-[0-9.]+")


def _rd(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _udev(udev, devno):
    """ID_FS_TYPE / ID_FS_LABEL from udev's database (/run/udev/data/b<maj>:<min>, world-readable)."""
    out = {}
    try:
        with open(os.path.join(udev, "b" + devno)) as f:
            for line in f:
                k, _, v = line.strip()[2:].partition("=") if line.startswith("E:") else ("", "", "")
                if k in ("ID_FS_TYPE", "ID_FS_LABEL"):
                    out[k] = v
    except OSError:
        pass
    return out


def size_text(n):
    return "%d GB" % round(n / 1e9) if n >= 1e9 else "%d MB" % max(1, round(n / 1e6))


def usb_disks(sys_root="/sys", udev="/run/udev/data"):
    """USB mass-storage disks: [{disk, busid, socket, model, size, parts: [{dev, size, fstype, label}]}]. A disk
    with no partition table is its own one part."""
    base = os.path.join(sys_root, "block")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for disk in names:
        if not re.fullmatch(r"sd[a-z]", disk):
            continue
        real = os.path.realpath(os.path.join(base, disk))
        comps = real.split("/")
        busids = [c for c in comps if _BUSID.fullmatch(c)]
        if not any(re.fullmatch(r"usb[0-9]+", c) for c in comps) or not busids:
            continue   # not on USB
        parts = []
        for p in sorted(os.listdir(real)):
            if re.fullmatch(re.escape(disk) + r"[0-9]+", p) and os.path.exists(os.path.join(real, p, "partition")):
                parts.append(p)
        rows = []
        for dev in parts or [disk]:
            d = real if dev == disk else os.path.join(real, dev)
            fs = _udev(udev, _rd(os.path.join(d, "dev")))
            rows.append({"dev": dev, "size": int(_rd(os.path.join(d, "size")) or 0) * 512,
                         "fstype": fs.get("ID_FS_TYPE", ""), "label": fs.get("ID_FS_LABEL", "")})
        vendor, model = _rd(os.path.join(real, "device/vendor")), _rd(os.path.join(real, "device/model"))
        out.append({"disk": disk, "busid": busids[-1], "socket": socket_of(busids[-1]),
                    "model": " ".join(w for w in (vendor, model) if w and w.upper() not in ("USB", "GENERIC")) or "USB drive",
                    "size": int(_rd(os.path.join(real, "size")) or 0) * 512, "parts": rows})
    return out
