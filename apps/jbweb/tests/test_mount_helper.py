"""The root helper's USB drive verbs (usb-mount-/usb-mountrw-/usb-umount-<dev>, usb-eject-<disk>) against a fake
/sys/class/block and fake mount tools, the USB/IP <-> mount exclusion on the helper's side, and the usbipd address
filter (the drop-in with jumpboxd's hotspot subnet, refused without cgroup BPF or with a public subnet)."""
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(APP, "packaging", "jbweb-script")
USBDEV = "devices/platform/soc/3f980000.usb/usb1/1-1/1-1.2"


def wr(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


@unittest.skipUnless(shutil.which("sh") and shutil.which("awk"), "needs a POSIX shell")
class MountHelperTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        T = self.T = self.t.name
        self.sys, self.blk, self.media, self.mounts = (os.path.join(T, x) for x in ("sys", "blk", "media", "mounts"))
        self.out, self.log, self.bin = os.path.join(T, "out"), os.path.join(T, "log"), os.path.join(T, "bin")
        os.makedirs(self.blk)
        wr(self.mounts, "/dev/mmcblk0p2 / ext4 rw 0 0\n")
        disk = os.path.join(self.sys, USBDEV, "1-1.2:1.0/host0/target0:0:0/0:0:0:0/block/sda")
        self.disk = disk
        wr(os.path.join(disk, "dev"), "8:0\n")
        wr(os.path.join(disk, "device/delete"), "")
        wr(os.path.join(disk, "sda1/dev"), "8:1\n")
        wr(os.path.join(disk, "sda2/dev"), "8:2\n")
        ata = os.path.join(self.sys, "devices/platform/soc/ata1/host1/target1:0:0/1:0:0:0/block/sdb")
        wr(os.path.join(ata, "dev"), "8:16\n")
        mmc = os.path.join(self.sys, "devices/platform/soc/3f202000.mmc/mmc_host/mmc0/mmc0:aaaa/block/mmcblk0")
        wr(os.path.join(mmc, "dev"), "179:0\n")
        for name, target in (("sda", disk), ("sda1", disk + "/sda1"), ("sda2", disk + "/sda2"), ("sdb", ata), ("mmcblk0", mmc)):
            os.symlink(target, os.path.join(self.blk, name))
        usb = os.path.join(self.sys, "bus/usb")
        self.usb = usb
        for d in ("usb-storage", "usbip-host"):
            os.makedirs(os.path.join(usb, "drivers", d))
        dev = os.path.join(usb, "devices/1-1.2")
        wr(os.path.join(dev, "idVendor"), "0781\n")
        wr(os.path.join(dev, "idProduct"), "5581\n")
        wr(os.path.join(dev, "bDeviceClass"), "00\n")
        os.symlink(os.path.join(usb, "drivers/usb-storage"), os.path.join(dev, "driver"))
        self.fs = {"sda1": ("vfat", "ESD-USB"), "sda2": ("ntfs", "Win Data")}
        logw = 'echo "$(basename "$0") $*" >>"%s"\n' % self.log
        wr(os.path.join(self.bin, "mount"), "#!/bin/sh\n" + logw +
           'case "$2" in remount*) exit 0;; esac\n'
           'mp=; for a; do dev=$mp; mp=$a; done\n'
           'echo "$dev $mp fake ro 0 0" >>"%s"\n' % self.mounts, 0o755)
        wr(os.path.join(self.bin, "umount"), "#!/bin/sh\n" + logw +
           'grep -v " $1 " "%s" >"%s.n"; mv "%s.n" "%s"\n' % ((self.mounts,) * 4), 0o755)
        wr(os.path.join(self.bin, "blkid"), "#!/bin/sh\n" + 'eval "dev=\\${$#}"; cat "%s/blkid/$(basename $dev).$4" 2>/dev/null\n' % T, 0o755)
        for c in ("sync", "modprobe", "usbip"):
            wr(os.path.join(self.bin, c), "#!/bin/sh\n" + logw, 0o755)
        wr(os.path.join(self.bin, "systemctl"), "#!/bin/sh\n" + logw +
           'case "$1" in show) echo "${FAKE_DENY-0.0.0.0/0 ::/0}";; esac\n', 0o755)
        for dev, (t, label) in self.fs.items():
            wr(os.path.join(T, "blkid", dev + ".TYPE"), t)
            wr(os.path.join(T, "blkid", dev + ".LABEL"), label)
        wr(os.path.join(T, "kconfig"), "CONFIG_BPF_SYSCALL=y\nCONFIG_CGROUP_BPF=y\n")
        wr(os.path.join(T, "cgroup/cgroup.controllers"), "cpu io\n")

    def tearDown(self):
        self.t.cleanup()

    def run_verb(self, verb, **env):
        e = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_SYSBLK=self.blk, JBW_MOUNTS=self.mounts,
                 JBW_MEDIA=self.media, JBW_MOUNT=os.path.join(self.bin, "mount"), JBW_UMOUNT=os.path.join(self.bin, "umount"),
                 JBW_BLKID=os.path.join(self.bin, "blkid"), JBW_SYNC=os.path.join(self.bin, "sync"),
                 JBW_SYSTEMCTL=os.path.join(self.bin, "systemctl"), JBW_MODPROBE=os.path.join(self.bin, "modprobe"),
                 JBW_USBIP=os.path.join(self.bin, "usbip"), JBW_USB=self.usb, JBW_PI_UID="1000", JBW_PI_GID="1000",
                 JBW_JBCTL=os.path.join(self.T, "noctl"), JBW_DROPIN=os.path.join(self.T, "dropin"),
                 JBW_CGROUP=os.path.join(self.T, "cgroup"), JBW_KCONFIG=os.path.join(self.T, "kconfig"))
        e.update(env)
        if os.path.exists(self.log):
            os.unlink(self.log)
        rc = subprocess.run(["sh", SCRIPT, verb], env=e, capture_output=True).returncode
        out = ""
        if os.path.exists(os.path.join(self.out, verb + ".out")):
            with open(os.path.join(self.out, verb + ".out")) as f:
                out = f.read()
        return rc, out, self.calls()

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def mounted(self):
        with open(self.mounts) as f:
            return {ln.split()[0]: ln.split()[1] for ln in f}

    def test_mount_read_only_owned_by_pi_at_label(self):
        rc, out, calls = self.run_verb("usb-mount-sda1")
        mp = os.path.join(self.media, "ESD-USB")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, ["mount -t vfat -o ro,nosuid,nodev,noexec,uid=1000,gid=1000,umask=022,flush /dev/sda1 " + mp])
        self.assertEqual(self.mounted()["/dev/sda1"], mp)
        self.assertTrue(os.path.isdir(mp))
        rc, out, calls = self.run_verb("usb-mountrw-sda1")   # Make writable: a remount
        self.assertEqual((rc, calls), (0, ["mount -o remount,rw " + mp]))

    def test_ntfs_read_only_through_ntfs3_ext4_and_unknown(self):
        rc, out, calls = self.run_verb("usb-mountrw-sda2")
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("NTFS", out)
        rc, out, calls = self.run_verb("usb-mount-sda2")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["mount -t ntfs3 -o ro,nosuid,nodev,noexec,uid=1000,gid=1000,umask=022 /dev/sda2 "
                                 + os.path.join(self.media, "Win_Data")])
        wr(os.path.join(self.T, "blkid/sda1.TYPE"), "ext4")
        rc, out, calls = self.run_verb("usb-mount-sda1")
        self.assertEqual(calls, ["mount -t ext4 -o ro,nosuid,nodev,noexec /dev/sda1 " + os.path.join(self.media, "ESD-USB")])
        wr(os.path.join(self.T, "blkid/sda1.TYPE"), "btrfs")
        os.unlink(self.mounts)
        wr(self.mounts, "")
        rc, out, calls = self.run_verb("usb-mount-sda1")
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("unsupported filesystem 'btrfs'", out)

    def test_only_usb_block_devices_and_well_formed_verbs(self):
        rc, out, calls = self.run_verb("usb-mount-sdb")   # SATA, not USB
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("not a USB drive", out)
        shutil.rmtree(self.out)
        for v in ("usb-mount-mmcblk0", "usb-mount-mmcblk0p2", "usb-mount-sda1;reboot", "usb-mount-../sda", "usb-mount-",
                  "usb-mount-foo-sda1", "usb-eject-sda1", "usb-umount-SDA1", "usb-mountx-sda1", "usb-mount-sda1\nsdb"):
            rc, out, calls = self.run_verb(v)
            self.assertEqual((rc, calls), (2, []), v)
        self.assertFalse(os.path.exists(self.out) and os.listdir(self.out))

    def test_shared_over_usbip_never_mounted(self):
        drv = os.path.join(self.usb, "devices/1-1.2/driver")
        os.unlink(drv)
        os.symlink(os.path.join(self.usb, "drivers/usbip-host"), drv)
        rc, out, calls = self.run_verb("usb-mount-sda1")
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("USB/IP", out)

    def test_umount_and_eject(self):
        self.run_verb("usb-mount-sda1")
        self.run_verb("usb-mount-sda2")
        rc, out, calls = self.run_verb("usb-umount-sda1")
        self.assertEqual((rc, calls[0], calls[1]), (0, "sync ", "umount " + os.path.join(self.media, "ESD-USB")))
        self.assertFalse(os.path.exists(os.path.join(self.media, "ESD-USB")))
        rc, out, calls = self.run_verb("usb-eject-sda")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, ["sync ", "umount " + os.path.join(self.media, "Win_Data")])
        with open(os.path.join(self.disk, "device/delete")) as f:
            self.assertEqual(f.read(), "1\n")
        wr(self.mounts, "/dev/sda1 /mnt/elsewhere vfat rw 0 0\n")   # not jbweb's mount: left alone
        for v in ("usb-umount-sda1", "usb-eject-sda"):
            rc, out, calls = self.run_verb(v)
            self.assertEqual((rc, [c for c in calls if c.startswith("umount")]), (3, []), v)

    def test_share_refused_while_a_drive_on_it_is_mounted(self):
        self.run_verb("usb-mount-sda1")
        rc, out, calls = self.run_verb("usb-share-1-1.2")
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("mounted", out)

    def test_usbipd_filter_dropin_with_the_hotspot_subnet(self):
        rc, out, calls = self.run_verb("usb-share-1-1.2")   # jumpboxd down: its default subnet
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.T, "dropin/50-hotspot.conf")) as f:
            self.assertEqual(f.read(), "[Service]\nIPAddressAllow=10.77.0.0/24 10.78.0.0/24\n")   # + the Bluetooth network
        self.assertEqual(calls[:3], ["systemctl daemon-reload", "systemctl show -p IPAddressDeny --value jbweb-usbipd.service",
                                     "modprobe usbip-host"])
        self.assertEqual(calls[-1], "systemctl start jbweb-usbipd.service")
        rc, out, calls = self.run_verb("usb-share-1-1.2")
        self.assertNotIn("systemctl daemon-reload", calls)   # unchanged: no reload
        for reply, ok in (("OK 10.9.0.0/24", True), ("OK 203.0.113.0/24", False), ("OK 127.0.0.0/8", False),
                          ("OK 10.0.0.0/8", False), ("ERR busy", False), ("OK junk", False)):
            rc, out, calls = self.with_ctl(reply)
            if ok:
                self.assertEqual(rc, 0, out)
                with open(os.path.join(self.T, "dropin/50-hotspot.conf")) as f:
                    self.assertEqual(f.read(), "[Service]\nIPAddressAllow=10.9.0.0/24 10.78.0.0/24\n")
            else:
                self.assertEqual(rc, 3, reply)
                self.assertIn("not a private IPv4 range", out)
                self.assertFalse(any(c.startswith(("usbip", "modprobe")) for c in calls), reply)

    def with_ctl(self, reply):
        path = os.path.join(self.T, "ctl")
        if os.path.exists(path):
            os.unlink(path)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)

        def answer():
            c, _ = srv.accept()
            with c:
                if c.recv(100) == b"get subnet\n":
                    c.sendall(reply.encode() + b"\n")
        th = threading.Thread(target=answer)
        th.start()
        try:
            return self.run_verb("usb-share-1-1.2", JBW_JBCTL=path)
        finally:
            th.join(5)
            srv.close()

    def test_no_cgroup_bpf_or_filter_refuses_to_share(self):
        wr(os.path.join(self.T, "kconfig"), "CONFIG_BPF_SYSCALL=y\n# CONFIG_CGROUP_BPF is not set\n")
        rc, out, calls = self.run_verb("usb-share-1-1.2")
        self.assertEqual((rc, calls), (3, []))
        self.assertIn("can't restrict USB/IP to Tailscale/hotspot on this kernel", out)
        wr(os.path.join(self.T, "kconfig"), "CONFIG_CGROUP_BPF=y\n")
        os.unlink(os.path.join(self.T, "cgroup/cgroup.controllers"))   # cgroup v1: no BPF filters either
        self.assertEqual(self.run_verb("usb-share-1-1.2")[0], 3)
        wr(os.path.join(self.T, "cgroup/cgroup.controllers"), "cpu\n")
        rc, out, calls = self.run_verb("usb-share-1-1.2", FAKE_DENY="")
        self.assertEqual(rc, 3)
        self.assertIn("filter is not in force", out)
        self.assertFalse(any(c.startswith(("usbip", "modprobe")) for c in calls))


if __name__ == "__main__":
    unittest.main()
