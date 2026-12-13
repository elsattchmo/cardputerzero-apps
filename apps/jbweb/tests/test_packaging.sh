#!/usr/bin/env bash
# Builds the .deb and checks contents, unit, polkit rule and maintainer scripts. Run in WSL/Linux as root:
#   bash apps/jbweb/tests/test_packaging.sh
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
PK="$HERE/packaging"
VER="$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' "$HERE/jbweb/__init__.py")"
DEB="$HERE/dist/jbweb_${VER}_all.deb"
PDEB="$HERE/dist/jbweb-private_${VER}_all.deb"   # built only where jbweb/private exists
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }

CR="$(printf '\r')"
PS_=""; [ -d "$PK/private" ] && PS_="private/postinst private/prerm private/postrm"   # jbweb-private's (the add-on's tree only)
for s in build-deb.sh postinst prerm postrm $PS_ jbweb-update jbweb-script jbweb-usbipd.service jbweb-usbip.conf jbweb-files.service jbweb-ftp.service 50-jbweb-backup.conf jbweb-btd jbweb-btd.service 50-jbweb-btpan.conf; do
    check "$s: LF only" "[ -f '$PK/$s' ] && ! grep -q '$CR' '$PK/$s'"
    case $s in *.service | *.conf | jbweb-btd) ;; *) check "bash -n $s" "bash -n '$PK/$s'" ;; esac
done
for s in postinst prerm postrm $PS_; do check "sh -n $s" "sh -n '$PK/$s'"; done

U="$PK/jbwebd.service"
for l in 'User=jbweb' 'Group=jbweb' 'SupplementaryGroups=jumpbox video dialout spi input' 'NoNewPrivileges=yes' 'ProtectSystem=strict' \
         'ReadWritePaths=/etc/jbweb /var/lib/jbweb -/srv/backups/files' 'RuntimeDirectory=jbweb' 'RuntimeDirectoryMode=0755' \
         'ProtectHome=yes' 'PrivateTmp=yes' 'MemoryMax=128M' 'Restart=always' 'RestartSec=5' 'KillMode=mixed' \
         'ExecStart=/usr/bin/jbweb serve' 'WantedBy=multi-user.target' 'RuntimeDirectoryPreserve=restart' \
         'Environment=MALLOC_ARENA_MAX=2' 'Environment=MALLOC_MMAP_THRESHOLD_=131072'; do
    check "unit: $l" "grep -qxF '$l' '$U'"
done
check "unit: no RestrictAddressFamilies/IPAddressDeny" "[ -f '$U' ] && ! grep -qE '^(RestrictAddressFamilies|IPAddressDeny)' '$U'"

R="$PK/50-jbweb.rules"
check "polkit: user jbweb, verb start, jbweb-update@ units only" \
    "grep -qF 'subject.user == \"jbweb\"' '$R' && grep -qF 'lookup(\"verb\") == \"start\"' '$R' && grep -qF 'jbweb-update@' '$R' && [ \$(grep -c subject.user '$R') = 1 ]"
polkit_script() {   # one jbweb-script@ pattern, exactly the root verbs
    grep -qF '/^jbweb-script@(hdmi-on|tune-status|tune-apply|tune-revert|reboot|svc-status|svc-(lightdm|bluetooth|btaudio|nfs|udisks2|accounts|raspyjack|caddy|gps|zeroclaw)-(on|off)|usb-(share|unshare)-[0-9]+-[0-9.]+|usb-(mount|mountrw|umount)-sd[a-z][0-9]*|usb-eject-sd[a-z]|backup-passwd|ftp-(start|start-ts|stop)|bt-(list|scan)|bt-(pair|connect|disconnect|trust|remove|rfbind|rfrelease)-[0-9a-f]{12}|cap-(on|off|detect|sw0-low|sw0-uart)|usb-replug-[234]|cam-(on|off))\.service$/' "$R" && [ "$(grep -c jbweb-script@ "$R")" = 1 ]
}
polkit_ids() {   # the rule's service ids are exactly the helper's
    [ "$(sed -n 's/^SVC_IDS="\(.*\)"$/\1/p' "$PK/jbweb-script" | tr ' ' '|')" = "lightdm|bluetooth|btaudio|nfs|udisks2|accounts|raspyjack|caddy|gps|zeroclaw" ]
}
check "polkit: jbweb-script@ units only for the fixed root verbs" polkit_script
check "polkit: service ids match the helper" polkit_ids
SC="$PK/jbweb-script@.service"
for l in 'Type=oneshot' 'User=root' 'ExecStart=/usr/lib/jbweb/jbweb-script %i' 'TimeoutStartSec=300'; do
    check "script unit: $l" "grep -qxF '$l' '$SC'"
done
check "script unit: no mount namespace (USB drive mounts must reach the host)"     "! grep -qE '^(PrivateTmp|PrivateDevices|ProtectSystem|ProtectHome|PrivateMounts|ReadOnlyPaths|ReadWritePaths|TemporaryFileSystem|MountFlags)=' '$SC'"

# the script helper against fakes: a cp0-tune that echoes, a DRM tree, a systemctl that logs
H="$T/h"; mkdir -p "$H/out" "$H/drm/card1-HDMI-A-1" "$H/drm/card1-DSI-1"
: >"$H/drm/card1-HDMI-A-1/status"; : >"$H/drm/card1-DSI-1/status"
printf '#!/bin/sh\necho "tune $1"; [ "$1" = apply ] && exit 1; exit 0\n' >"$H/tune"
printf '#!/bin/sh\necho "systemctl $*" >>"%s/sysctl.log"\ncase "$1$2" in is-enabled*|--useris-enabled) echo disabled;; is-active*|--useris-active) echo inactive;; show*) echo "0.0.0.0/0 ::/0";; esac\n' "$H" >"$H/systemctl"
printf '#!/bin/sh\necho "runuser $1 $2 XDG=$XDG_RUNTIME_DIR" >>"%s/sysctl.log"\nshift 3\nexec "$@"\n' "$H" >"$H/runuser"
chmod +x "$H/tune" "$H/systemctl" "$H/runuser"
hs() { JBW_TEST=1 JBW_OUT="$H/out" JBW_TUNE="$H/tune" JBW_DRM="$H/drm" JBW_SYSTEMCTL="$H/systemctl" JBW_RUNUSER="$H/runuser" JBW_PI_UID=1000 \
    JBW_SVC_EXTRA="$H/no-svc-extra" sh "$PK/jbweb-script" "$@" >/dev/null 2>&1; }
h_svc_group() { : >"$H/sysctl.log"; hs svc-btaudio-on && grep -qx "systemctl enable --now bluealsa.service" "$H/sysctl.log" \
    && grep -qx "systemctl enable --now bluealsa-aplay.service" "$H/sysctl.log" && [ "$(grep -c -e '--now' "$H/sysctl.log")" = 2 ]; }
h_svc_off() { : >"$H/sysctl.log"; hs svc-gps-off && grep -qx "systemctl disable --now gpsd.socket" "$H/sysctl.log" && grep -qx "systemctl disable --now gpsd.service" "$H/sysctl.log"; }
h_svc_user() { : >"$H/sysctl.log"; hs svc-zeroclaw-on && grep -qx "runuser -u pi XDG=/run/user/1000" "$H/sysctl.log" \
    && grep -qx "systemctl --user enable --now zeroclaw.service" "$H/sysctl.log" && ! grep -q "^systemctl enable" "$H/sysctl.log"; }
h_svc_bad() { : >"$H/sysctl.log"; hs svc-sshd-on; [ $? = 2 ] || return 1; hs "svc-bluetooth;x-on"; [ $? = 2 ] || return 1; hs svc-bluetooth-maybe; [ $? = 2 ] && [ ! -s "$H/sysctl.log" ]; }
h_svc_status() { hs svc-status && grep -qx "nfs rpcbind.socket disabled inactive" "$H/out/svc-status.out" \
    && grep -qx "zeroclaw zeroclaw.service disabled inactive" "$H/out/svc-status.out" && [ "$(wc -l <"$H/out/svc-status.out")" = 15 ]; }
check "script helper: a grouped service row switches each of its units" h_svc_group
check "script helper: service off is disable --now" h_svc_off
check "script helper: a user unit goes through pi's user manager" h_svc_user
check "script helper: unknown service ids or modes refused, nothing run" h_svc_bad
check "script helper: svc-status lists every unit's state" h_svc_status
h_unknown() { rm -f "$H"/out/*; hs "status; reboot"; [ $? = 2 ] && [ -z "$(ls "$H/out")" ] && { hs; [ $? = 2 ]; }; }
h_status() { hs tune-status && [ "$(cat "$H/out/tune-status.out")" = "tune status" ] && [ "$(cat "$H/out/tune-status.code")" = 0 ]; }
h_fail() { hs tune-apply; [ $? = 1 ] && [ "$(cat "$H/out/tune-apply.code")" = 1 ] && grep -qx 'tune apply' "$H/out/tune-apply.out"; }
h_hdmi() { hs hdmi-on && [ "$(cat "$H/drm/card1-HDMI-A-1/status")" = on ] && [ ! -s "$H/drm/card1-DSI-1/status" ]; }
h_nohdmi() { rm -r "$H/drm/card1-HDMI-A-1"; hs hdmi-on; [ $? = 1 ] && grep -q 'no HDMI connector' "$H/out/hdmi-on.out"; }
h_reboot() { hs reboot && grep -qx 'systemctl reboot' "$H/sysctl.log"; }
h_files() { [ "$(stat -c %a "$H/out/reboot.out")" = 644 ] && [ "$(stat -c %a "$H/out")" = 755 ] && ! ls "$H/out" | grep -q tmp; }
check "script helper: unknown or no verb refused (exit 2), nothing written" h_unknown
check "script helper: tune-status output and exit code" h_status
check "script helper: a failing tune-apply keeps its exit code" h_fail
check "script helper: hdmi-on forces the HDMI connector on, only HDMI" h_hdmi
check "script helper: hdmi-on without a connector fails and says so" h_nohdmi
check "script helper: reboot asks systemd" h_reboot
check "script helper: output world-readable, no temp files left" h_files

# USB passthrough verbs against a fake /sys/bus/usb, a usbip and modprobe that log, the systemctl above
U2="$H/usb"
mkusb() {   # mkusb <busid> <vid> <pid> <class>
    mkdir -p "$U2/devices/$1"; echo "$2" >"$U2/devices/$1/idVendor"; echo "$3" >"$U2/devices/$1/idProduct"; echo "$4" >"$U2/devices/$1/bDeviceClass"
}
rm -rf "$U2"; mkdir -p "$U2/drivers/usbip-host"; : >"$U2/drivers/usbip-host/bind"
mkusb 1-1 05e3 0610 09; mkusb 1-1.1 0fe6 9900 00; mkusb 1-1.2 0403 6001 00; mkusb 1-1.3 1a40 0101 09; mkusb 1-1.3.1 0781 5567 00
mkusb 2-1 0fe6 9900 00
printf '#!/bin/sh
echo "usbip $*" >>"%s/sysctl.log"
case "$1" in bind) ln -s ../../devices/$3 "%s/drivers/usbip-host/$3";; unbind) rm -f "%s/drivers/usbip-host/$3";; esac
' "$H" "$U2" "$U2" >"$H/usbip"
printf '#!/bin/sh
echo "modprobe $*" >>"%s/sysctl.log"
' "$H" >"$H/modprobe"
chmod +x "$H/usbip" "$H/modprobe"
mkdir -p "$H/cgroup"; : >"$H/cgroup/cgroup.controllers"; echo CONFIG_CGROUP_BPF=y >"$H/kconfig"
hu() { : >"$H/sysctl.log"; JBW_USB="$U2" JBW_USBIP="$H/usbip" JBW_MODPROBE="$H/modprobe" JBW_SYSBLK="$H/noblk" JBW_CGROUP="$H/cgroup" \
    JBW_KCONFIG="$H/kconfig" JBW_JBCTL="$H/noctl" JBW_DROPIN="$H/dropin" hs "$@"; }
h_usb_share() { hu usb-share-1-1.2 && grep -qx "modprobe usbip-host" "$H/sysctl.log" && grep -qx "usbip bind -b 1-1.2" "$H/sysctl.log"     && grep -qx "systemctl start jbweb-usbipd.service" "$H/sysctl.log" && [ -L "$U2/drivers/usbip-host/1-1.2" ]; }
h_usb_two() { hu usb-share-1-1.3.1 && hu usb-unshare-1-1.2 && grep -qx "usbip unbind -b 1-1.2" "$H/sysctl.log"     && ! grep -q "stop jbweb-usbipd" "$H/sysctl.log"; }
h_usb_last() { hu usb-unshare-1-1.3.1 && grep -qx "systemctl stop jbweb-usbipd.service" "$H/sysctl.log"; }
h_usb_gone() { hu usb-unshare-9-9 && ! grep -q "^usbip" "$H/sysctl.log" && grep -qx "systemctl stop jbweb-usbipd.service" "$H/sysctl.log"; }
h_usb_deny() {   # the internal hub, the Ethernet (by bus id and by vendor:product anywhere), any hub, a missing device
    for b in 1-1 1-1.1 2-1 1-1.3 1-1.9; do hu "usb-share-$b"; [ $? = 3 ] || return 1; done
    ! grep -qE "^(usbip|modprobe|systemctl)" "$H/sysctl.log" && grep -q "refused" "$H/out/usb-share-1-1.9.out"
}
h_usb_bad() {   # bus ids that are not digits-dash-digits/dots never reach usbip, nor write output
    rm -f "$H"/out/*
    for v in "usb-share-1-1.2;reboot" "usb-share-../1-1" "usb-share-" "usb-share-1-1.2 x" "usb-share-usb1" "usb-unshare-\$(id)"              "$(printf 'usb-share-1-1.2
1-1.3')"; do hu "$v"; [ $? = 2 ] || return 1; done
    [ -z "$(ls "$H/out")" ] && [ ! -s "$H/sysctl.log" ]
}
check "script helper: usb-share loads usbip-host, binds the device, starts usbipd" h_usb_share
check "script helper: usb-unshare unbinds; usbipd stays while another device is shared" h_usb_two
check "script helper: the last usb-unshare stops usbipd" h_usb_last
check "script helper: usb-unshare of a gone device only looks after usbipd" h_usb_gone
check "script helper: internal hub, Ethernet, hubs and missing devices refused (exit 3), nothing run" h_usb_deny
check "script helper: malformed bus ids refused (exit 2), nothing run or written" h_usb_bad
polkit_busid() {   # the polkit pattern takes a share verb and refuses junk around the bus id
    re=$(grep -F 'jbweb-script@(' "$R" | sed 's/.*jbweb-script@//; s/\\.service.*//')
    for ok in usb-share-1-1.2 usb-unshare-1-1.3.1 svc-gps-on usb-mount-sda1 usb-mountrw-sdb usb-umount-sda12 usb-eject-sda \
              backup-passwd ftp-start ftp-start-ts ftp-stop; do echo "$ok" | grep -Eqx "$re" || return 1; done
    for no in "usb-share-1-1.2;x" usb-share-usb1 usb-share- usb-mount-1-1.2 "usb-share-1-1.2 x" usb-mount-mmcblk0p1 usb-eject-sda1 "usb-mount-sda1;x" usb-mount-sda1x \
              ftp-start-x ftp-restart backup-passwd-root "ftp-stop;x"; do echo "$no" | grep -Eqx "$re" && return 1; done
    return 0
}
check "polkit: the USB verbs' bus id pattern" polkit_busid
polkit_update() {   # one jbweb-update@ pattern: an uploaded .deb or a set list id, nothing else
    grep -qF '/^jbweb-update@([a-z0-9._-]+\.deb|set-[a-z0-9]{8,32})\.service$/' "$R" && [ "$(grep -c 'jbweb-update@' "$R")" = 1 ] || return 1
    re=$(grep -F '/^jbweb-update@' "$R" | sed 's/.*\/\^//; s/\$\/.*//')
    for ok in jbweb-update@a.deb.service jbweb-update@jumpbox_0.4.0_arm64.deb.service jbweb-update@set-abcd1234.service \
              "jbweb-update@set-$(printf '%032d' 7).service"; do echo "$ok" | grep -Eqx "$re" || return 1; done
    for no in "jbweb-update@set-../x.service" jbweb-update@set-abc.service jbweb-update@set-ABCD1234.service \
              "jbweb-update@set-$(printf '%033d' 7).service" jbweb-update@set-abcd1234.list.service jbweb-update@set-abcd_1234.service \
              "jbweb-update@a.deb;x.service" jbweb-update@a.txt.service; do echo "$no" | grep -Eqx "$re" && return 1; done
    return 0
}
check "polkit: jbweb-update@ takes a .deb or a set-<id>" polkit_update
UD="$PK/jbweb-usbipd.service"
for l in 'ExecStart=usbipd' 'ExecStartPre=modprobe usbip-host' 'Restart=on-failure' 'IPAddressDeny=any' \
         'IPAddressAllow=localhost 100.64.0.0/10 fd7a:115c:a1e0::/48'; do
    check "usbipd unit: $l" "grep -qxF '$l' '$UD'"
done
check "usbipd unit: never enabled (no [Install])" "! grep -q '^\[Install\]' '$UD'"
h_usb_dropin() { hu usb-unshare-1-1.2; rm -rf "$H/dropin"; hu usb-share-1-1.2 && [ "$(cat "$H/dropin/50-hotspot.conf")" = "$(printf '[Service]\nIPAddressAllow=10.77.0.0/24 10.78.0.0/24')" ] \
    && grep -qx "systemctl daemon-reload" "$H/sysctl.log"; }
h_usb_nobpf() { hu usb-unshare-1-1.2; echo '# CONFIG_CGROUP_BPF is not set' >"$H/kconfig"; hu usb-share-1-1.2; rc=$?; echo CONFIG_CGROUP_BPF=y >"$H/kconfig"
    [ $rc = 3 ] && grep -q "can't restrict USB/IP" "$H/out/usb-share-1-1.2.out" && ! grep -qE '^(usbip|modprobe)' "$H/sysctl.log"; }
check "script helper: usb-share writes the usbipd drop-in with the hotspot subnet" h_usb_dropin
check "script helper: no cgroup BPF, no sharing" h_usb_nobpf

# the backup server: FTP unit, its address filter drop-in, sshd's Match block for jbbackup only
FT="$PK/jbweb-ftp.service"
for l in 'User=jbbackup' 'Group=jbbackup' 'ExecStart=/usr/bin/python3 /usr/lib/jbweb/jbweb-ftp' 'LoadCredential=hash:/etc/jbweb-ftp.hash' \
         'AmbientCapabilities=CAP_NET_BIND_SERVICE' 'CapabilityBoundingSet=CAP_NET_BIND_SERVICE' 'NoNewPrivileges=yes' \
         'IPAddressDeny=any' 'IPAddressAllow=localhost' 'ReadWritePaths=/srv/backups/files' 'ProtectSystem=strict' \
         'UMask=0002' 'RuntimeMaxSec=4h'; do
    check "ftp unit: $l" "grep -qxF '$l' '$FT'"
done
check "ftp unit: never enabled (no [Install])" "! grep -q '^\[Install\]' '$FT'"
check "ftp unit: its only IPAddressAllow is loopback (the rest comes from the drop-in)" "[ \$(grep -c '^IPAddressAllow=' '$FT') = 1 ]"
printf '[{"ifname":"wlan0","addr_info":[{"family":"inet","local":"198.51.100.24","prefixlen":24}]},{"ifname":"eth0","addr_info":[{"family":"inet","local":"192.0.2.250","prefixlen":24}]},{"ifname":"eth0.20","addr_info":[{"family":"inet","local":"10.20.0.250","prefixlen":24}]},{"ifname":"ap0","addr_info":[{"family":"inet","local":"10.77.0.1","prefixlen":24}]}]\n' >"$H/ip.json"
printf '#!/bin/sh\ncat "%s/ip.json"\n' "$H" >"$H/ip"; chmod +x "$H/ip"
: >"$H/ftp.hash"; echo 'scrypt$1$1$1$00$00' >"$H/ftp.hash"
hf() { : >"$H/sysctl.log"; JBW_IP="$H/ip" JBW_FTP_HASH="$H/ftp.hash" JBW_FTP_DROPIN="$H/ftpdrop" JBW_CGROUP="$H/cgroup" JBW_KCONFIG="$H/kconfig" hs "$@"; }
h_ftp_dropin() { hf ftp-start && [ "$(cat "$H/ftpdrop/50-allow.conf")" = "$(printf '[Service]\nIPAddressAllow=192.0.2.0/24 10.20.0.0/24 10.77.0.0/24')" ] \
    && grep -qx "systemctl restart jbweb-ftp.service" "$H/sysctl.log"; }
h_ftp_ts() { hf ftp-start-ts && grep -qx 'IPAddressAllow=192.0.2.0/24 10.20.0.0/24 10.77.0.0/24 100.64.0.0/10' "$H/ftpdrop/50-allow.conf"; }
h_ftp_nopw() { rm -f "$H/ftp.hash"; hf ftp-start; rc=$?; [ $rc = 3 ] && grep -qx 'refused: Set a backup password first' "$H/out/ftp-start.out" \
    && ! grep -q restart "$H/sysctl.log"; }
check "script helper: ftp-start writes the FTP drop-in with eth0, VLAN and hotspot subnets, never Wi-Fi" h_ftp_dropin
check "script helper: ftp-start-ts adds Tailscale" h_ftp_ts
check "script helper: ftp-start refused before a password is set" h_ftp_nopw
SD="$PK/50-jbweb-backup.conf"
sd_only_backup() {   # the first and last directives are the Match lines; everything between is indented, so nothing is global
    d=$(grep -v '^[[:space:]]*\(#\|$\)' "$SD")
    [ "$(printf '%s\n' "$d" | head -n 1)" = "Match User jbbackup" ] && [ "$(printf '%s\n' "$d" | tail -n 1)" = "Match all" ] &&
        [ "$(printf '%s\n' "$d" | grep -c '^Match')" = 2 ] && ! printf '%s\n' "$d" | sed '1d;$d' | grep -q '^[^[:space:]]'
}
check "sshd drop-in: applies to user jbbackup only" sd_only_backup
for l in 'ChrootDirectory /srv/backups' 'ForceCommand internal-sftp -d /files -u 0002' 'PasswordAuthentication yes' \
         'AllowTcpForwarding no' 'X11Forwarding no' 'DisableForwarding yes' 'PermitTTY no'; do
    check "sshd drop-in: $l" "grep -qxF '	$l' '$SD'"
done
if command -v sshd >/dev/null 2>&1 || [ -x /usr/sbin/sshd ]; then
    ssh-keygen -q -t ed25519 -N '' -f "$T/hostkey" >/dev/null 2>&1
    printf 'HostKey %s/hostkey\nInclude %s\nPasswordAuthentication no\n' "$T" "$SD" >"$T/sshd_config"
    check "sshd -t accepts the drop-in" "$(command -v sshd || echo /usr/sbin/sshd) -t -f '$T/sshd_config'"
else
    sd_keywords() {   # no sshd here: every directive is one sshd allows inside Match
        grep -v '^[[:space:]]*\(#\|$\)' "$SD" | sed '1d;$d' | awk '{print $1}' | while read -r k; do
            case $k in ChrootDirectory | ForceCommand | PasswordAuthentication | DisableForwarding | AllowTcpForwarding | \
                X11Forwarding | PermitTunnel | PermitTTY) ;; *) exit 1 ;; esac
        done
    }
    echo "skip sshd -t (no sshd here): keyword check instead"
    check "sshd drop-in: only keywords sshd allows in Match" sd_keywords
fi

rm -f "$DEB" "$PDEB"
if bash "$PK/build-deb.sh" >"$T/build.log" 2>&1; then ok "build-deb.sh"; else bad "build-deb.sh"; tail -30 "$T/build.log"; fi
check "deb exists" "[ -f '$DEB' ]"
dpkg-deb -c "$DEB" >"$T/list" 2>/dev/null
# mode, path (as dpkg-deb -c prints them)
while read -r m p; do
    check "deb: $p $m" "grep -E ' $p\$' '$T/list' | grep -q '^$m '"
done <<'LIST'
-rwxr-xr-x ./usr/bin/jbweb
-rw-r--r-- ./usr/share/doc/jbweb/README.md
-rw-r--r-- ./usr/share/doc/jbweb/copyright
-rwxr-xr-x ./usr/lib/jbweb/jbweb-update
-rwxr-xr-x ./usr/lib/jbweb/jbweb-script
-rwxr-xr-x ./usr/sbin/cp0-tune
-rw-r--r-- ./usr/lib/systemd/system/jbweb-script@.service
-rw-r--r-- ./usr/lib/jbweb/jbweb/system.py
-rw-r--r-- ./usr/lib/jbweb/static/system.js
-rw-r--r-- ./usr/lib/jbweb/static/app.css
-rwxr-xr-x ./usr/lib/jbweb/jbweb-audio
-rw-r--r-- ./usr/lib/systemd/user/jbweb-audio.service
-rwxr-xr-x ./usr/lib/jbweb/jbweb-shell
-rw-r--r-- ./usr/lib/systemd/user/jbweb-shell.service
-rw-r--r-- ./usr/lib/jbweb/static/mod/shell.js
-rw-r--r-- ./usr/lib/jbweb/static/vendor/xterm/xterm.js
-rw-r--r-- ./usr/lib/jbweb/static/vendor/xterm/LICENSE
-rw-r--r-- ./usr/lib/jbweb/static/mod/screen.js
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/screen.py
-rw-r--r-- ./usr/lib/udev/rules.d/60-jbweb-uinput.rules
-rw-r--r-- ./usr/lib/modules-load.d/jbweb-uinput.conf
-rw-r--r-- ./usr/lib/jbweb/jbweb/__init__.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/__main__.py
-rw-r--r-- ./usr/lib/jbweb/static/index.html
-rw-r--r-- ./usr/lib/systemd/system/jbwebd.service
-rw-r--r-- ./usr/lib/systemd/system/jbweb-update@.service
-rw-r--r-- ./usr/share/polkit-1/rules.d/50-jbweb.rules
-rw-r--r-- ./usr/lib/systemd/system/jbweb-usbipd.service
-rw-r--r-- ./usr/lib/modules-load.d/jbweb-usbip.conf
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/serial.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/usbip.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/usbmap.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/ioports.py
-rw-r--r-- ./usr/lib/jbweb/static/home.js
-rw-r--r-- ./usr/lib/jbweb/static/mod/serial.js
-rw-r--r-- ./usr/lib/jbweb/static/mod/usbip.js
-rwxr-xr-x ./usr/lib/jbweb/jbweb-files
-rw-r--r-- ./usr/lib/systemd/user/jbweb-files.service
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/files.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/dav.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/fileops.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/filelink.py
-rw-r--r-- ./usr/lib/jbweb/static/files.js
-rwxr-xr-x ./usr/lib/jbweb/jbweb-ftp
-rw-r--r-- ./usr/lib/systemd/system/jbweb-ftp.service
-rw-r--r-- ./etc/ssh/sshd_config.d/50-jbweb-backup.conf
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/backups.py
-rw-r--r-- ./usr/lib/jbweb/static/mod/backups.js
-rw-r--r-- ./usr/lib/jbweb/jbweb/firewall.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/fwstatus.py
-rw-r--r-- ./usr/lib/jbweb/static/firewall.js
-rwxr-xr-x ./usr/lib/jbweb/jbweb-btd
-rw-r--r-- ./usr/lib/systemd/system/jbweb-btd.service
-rw-r--r-- ./usr/lib/NetworkManager/conf.d/50-jbweb-btpan.conf
-rw-r--r-- ./usr/lib/jbweb/jbweb/btd.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/bluetooth.py
-rw-r--r-- ./usr/lib/jbweb/static/bluetooth.js
-rw-r--r-- ./usr/lib/jbweb/static/ble.js
-rw-r--r-- ./usr/lib/jbweb/static/mod/cyd.js
-rw-r--r-- ./usr/lib/jbweb/static/mod/nettools.js
-rw-r--r-- ./usr/lib/jbweb/jbweb/cydsock.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/nettools.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/cyd.py
-rw-r--r-- ./usr/lib/jbweb/jbweb/modules/nettools.py
LIST
check "deb: no bytecode shipped" "! grep -qE '__pycache__|\\.pyc' '$T/list'"
check "deb: no tests shipped" "! grep -q '/tests' '$T/list'"
check "deb: files owned by root" "! awk '{print \$2}' '$T/list' | grep -qv '^root/root\$'"
# the same deb for everyone: the add-on's files (any private/ dir) are jbweb-private's, never jbweb's
check "deb: no private path in it" "[ -s '$T/list' ] && ! awk '{print \$6}' '$T/list' | grep -qi private"

dpkg-deb -x "$DEB" "$T/root" && dpkg-deb -e "$DEB" "$T/ctl"
# none of the export's never-exported strings (the add-on's names among them) in any byte of it, README.md included;
# the list is not in the public tree, so there nothing to check against.
PS="$HERE/../../tools/export/private-strings.txt"
if [ -f "$PS" ]; then
    grep -v '^#' "$PS" | grep . >"$T/words"
    n=0
    while IFS= read -r w; do   # each counted on its own (case aside); titled by its line, so the output never shows it
        n=$((n + 1))
        check "deb: private string $n of the list: 0 bytes in it" \
            "[ \"\$(grep -r -a -i -F -c -e \"\$w\" '$T/root' '$T/ctl' | awk -F: '{n += \$NF} END {print n + 0}')\" = 0 ]"
    done <"$T/words"
else
    echo "skip the private-strings checks (no tools/export/private-strings.txt here)"
fi
C="$T/ctl/control"
FLOOR="$(sed -n 's/.*jumpbox (>= \([0-9.]*\)).*/\1/p' "$PK/build-deb.sh" | head -1)"   # the Depends floor, read as test_public_docs does
check "control: a jumpbox floor" "[ -n '$FLOOR' ]"
for f in 'Package: jbweb' "Version: $VER" 'Architecture: all' "Depends: python3 (>= 3.11), jumpbox (>= $FLOOR), polkitd, procps, usbip, kmod, mount, util-linux, openssh-server, passwd, iproute2," ' bluez, python3-dbus, python3-gi, dnsmasq-base, psmisc' \
         'Recommends: nmap, dnsutils, mtr-tiny, whois, nbtscan, fping, curl, openssl'; do
    check "control: $f" "grep -qxF '$f' '$C'"
done
check "control: Maintainer" "grep -qxF 'Maintainer: elsattchmo <noreply@example.invalid>' '$C'"
check "packaged copyright == source" "cmp '$PK/copyright' '$T/root/usr/share/doc/jbweb/copyright'"
check "packaged README == source" "cmp '$HERE/README.md' '$T/root/usr/share/doc/jbweb/README.md'"
check "wrapper" "[ \"\$(sed -n 2p '$T/root/usr/bin/jbweb')\" = 'PYTHONPATH=/usr/lib/jbweb exec /usr/bin/python3 -m jbweb \"\$@\"' ]"
check "packaged helper == source" "cmp '$PK/jbweb-update' '$T/root/usr/lib/jbweb/jbweb-update'"
check "packaged script helper == source" "cmp '$PK/jbweb-script' '$T/root/usr/lib/jbweb/jbweb-script'"
check "packaged script unit == source" "cmp '$SC' '$T/root/usr/lib/systemd/system/jbweb-script@.service'"
check "packaged cp0-tune == tools/device/cp0-tune.sh" "cmp '$HERE/../../tools/device/cp0-tune.sh' '$T/root/usr/sbin/cp0-tune'"
check "packaged audio helper == source" "cmp '$PK/jbweb-audio' '$T/root/usr/lib/jbweb/jbweb-audio'"
check "audio helper: LF, compiles" "! grep -q '$CR' '$PK/jbweb-audio' && python3 -m py_compile '$PK/jbweb-audio'"
AU="$PK/jbweb-audio.service"
for l in 'ExecStart=/usr/bin/python3 /usr/lib/jbweb/jbweb-audio' 'Restart=always' 'RestartSec=5' 'WantedBy=default.target'; do
    check "audio unit: $l" "grep -qxF '$l' '$AU'"
done
check "audio unit: no User= (it is a user unit)" "! grep -q '^User=' '$AU'"
check "packaged shell helper == source" "cmp '$PK/jbweb-shell' '$T/root/usr/lib/jbweb/jbweb-shell'"
check "shell helper: LF, compiles" "! grep -q '$CR' '$PK/jbweb-shell' && python3 -m py_compile '$PK/jbweb-shell'"
SU="$PK/jbweb-shell.service"
for l in 'ExecStart=/usr/bin/python3 /usr/lib/jbweb/jbweb-shell' 'Restart=always' 'RestartSec=5' 'WantedBy=default.target'; do
    check "shell unit: $l" "grep -qxF '$l' '$SU'"
done
check "shell unit: a user unit, and sudo works in it (no User=, no NoNewPrivileges=yes)" "! grep -qE '^(User=|NoNewPrivileges=yes)' '$SU'"
check "conffiles: only the sshd drop-in" "[ \"\$(cat '$T/ctl/conffiles')\" = /etc/ssh/sshd_config.d/50-jbweb-backup.conf ]"
check "packaged ftp server == source" "cmp '$PK/jbweb-ftp' '$T/root/usr/lib/jbweb/jbweb-ftp' && python3 -m py_compile '$PK/jbweb-ftp'"
check "packaged ftp unit == source" "cmp '$FT' '$T/root/usr/lib/systemd/system/jbweb-ftp.service'"
check "packaged sshd drop-in == source" "cmp '$SD' '$T/root/etc/ssh/sshd_config.d/50-jbweb-backup.conf'"
check "packaged files helper == source" "cmp '$PK/jbweb-files' '$T/root/usr/lib/jbweb/jbweb-files'"
check "files helper: LF, compiles" "! grep -q '$CR' '$PK/jbweb-files' && python3 -m py_compile '$PK/jbweb-files'"
FU="$PK/jbweb-files.service"
for l in 'ExecStart=/usr/bin/python3 /usr/lib/jbweb/jbweb-files' 'Restart=always' 'WantedBy=default.target' 'NoNewPrivileges=yes'; do
    check "files unit: $l" "grep -qxF '$l' '$FU'"
done
check "files unit: a user unit (no User=)" "! grep -q '^User=' '$FU'"
check "packaged service == source" "cmp '$U' '$T/root/usr/lib/systemd/system/jbwebd.service'"
# the screen mirror: /dev/fb0 is root:video (SupplementaryGroups above), /dev/uinput group jbweb by the udev rule;
# no device sandbox may hide them
check "unit: devices reachable (no PrivateDevices=yes, no DevicePolicy=)" "! grep -qE '^(PrivateDevices=yes|DevicePolicy=)' '$U'"
check "udev rule: uinput rw for group jbweb, also the static node"     "grep -qxF 'KERNEL==\"uinput\", SUBSYSTEM==\"misc\", GROUP=\"jbweb\", MODE=\"0660\", OPTIONS+=\"static_node=uinput\"' '$T/root/usr/lib/udev/rules.d/60-jbweb-uinput.rules'"
check "modules-load: usbip-host at boot" "[ \"\$(grep -v '^#' '$T/root/usr/lib/modules-load.d/jbweb-usbip.conf')\" = usbip-host ]"
BT="$PK/jbweb-btd.service"
for l in 'ExecStart=/usr/bin/python3 /usr/lib/jbweb/jbweb-btd' 'BindsTo=bluetooth.service' 'After=bluetooth.service' \
         'WantedBy=bluetooth.service' 'RuntimeDirectory=jbweb-btd' 'StateDirectory=jbweb-btd' 'Restart=on-failure' \
         'ExecStopPost=-/usr/bin/ip link del pan0'; do
    check "btd unit: $l" "grep -qxF '$l' '$BT'"
done
check "packaged btd == source, compiles" "cmp '$PK/jbweb-btd' '$T/root/usr/lib/jbweb/jbweb-btd' && python3 -m py_compile '$PK/jbweb-btd'"
check "packaged btd unit == source" "cmp '$BT' '$T/root/usr/lib/systemd/system/jbweb-btd.service'"
check "NetworkManager leaves pan0 and bnep* alone" "grep -qxF 'match-device=interface-name:pan0;interface-name:bnep*' '$T/root/usr/lib/NetworkManager/conf.d/50-jbweb-btpan.conf' && grep -qxF 'managed=0' '$T/root/usr/lib/NetworkManager/conf.d/50-jbweb-btpan.conf'"
check "packaged usbipd unit == source" "cmp '$UD' '$T/root/usr/lib/systemd/system/jbweb-usbipd.service'"
check "modules-load: uinput at boot" "[ \"\$(grep -v '^#' '$T/root/usr/lib/modules-load.d/jbweb-uinput.conf')\" = uinput ]"

# the add-on's package: with jbweb/private, its files only, for this exact jbweb; without it, none at all
if [ -d "$HERE/jbweb/private" ]; then
    check "private deb exists" "[ -f '$PDEB' ]"
    dpkg-deb -c "$PDEB" >"$T/plist" 2>/dev/null
    dpkg-deb -x "$PDEB" "$T/proot" && dpkg-deb -e "$PDEB" "$T/pctl"
    pfiles() {   # every source file of the add-on is in it, at its place under /usr/lib/jbweb
        for d in jbweb/private static/private; do
            for f in $(cd "$HERE" && find "$d" -name __pycache__ -prune -o -type f -print); do
                grep -qE "^-rw-r--r-- .* \./usr/lib/jbweb/$f\$" "$T/plist" || return 1
            done
        done
    }
    check "private deb: jbweb/private and static/private, every file 0644" pfiles
    check "private deb: stamped with this jbweb's version (private/_for.py), 0644" \
        "grep -qE '^-rw-r--r-- .* \./usr/lib/jbweb/jbweb/private/_for\.py\$' '$T/plist' && [ \"\$(cat '$T/proot/usr/lib/jbweb/jbweb/private/_for.py')\" = 'FOR = \"$VER\"' ]"
    check "private deb: the stamp is the build's only (none in the source tree)" "[ ! -e '$HERE/jbweb/private/_for.py' ]"
    check "private deb: /usr/lib/jbweb/jbweb/private/__init__.py" "grep -qE ' \./usr/lib/jbweb/jbweb/private/__init__\.py\$' '$T/plist'"
    check "private deb: svc-extra == source, 0644" "grep -qE '^-rw-r--r-- .* \./usr/lib/jbweb/svc-extra\$' '$T/plist' && cmp '$PK/private/svc-extra' '$T/proot/usr/lib/jbweb/svc-extra'"
    check "private deb: polkit rule == source, 0644" "grep -qE '^-rw-r--r-- .* \./usr/share/polkit-1/rules.d/51-jbweb-private\.rules\$' '$T/plist' && cmp '$PK/private/51-jbweb-private.rules' '$T/proot/usr/share/polkit-1/rules.d/51-jbweb-private.rules'"
    check "private deb: its copyright == jbweb's" "cmp '$PK/copyright' '$T/proot/usr/share/doc/jbweb-private/copyright'"
    check "private deb: the add-on's notes as its README.md" "cmp '$PK/private/README-private.md' '$T/proot/usr/share/doc/jbweb-private/README.md'"
    check "private deb: nothing else (no bytecode, nothing of jbweb's)" "! awk '{print \$6}' '$T/plist' | grep -vxE '\./|\./usr/|\./usr/lib/|\./usr/lib/jbweb/|\./usr/lib/jbweb/(jbweb|static)/|\./usr/lib/jbweb/(jbweb|static)/private/.*|\./usr/lib/jbweb/svc-extra|\./usr/share/|\./usr/share/polkit-1/|\./usr/share/polkit-1/rules\.d/|\./usr/share/polkit-1/rules\.d/51-jbweb-private\.rules|\./usr/share/doc/|\./usr/share/doc/jbweb-private/.*' | grep -q . && ! grep -qE '__pycache__|\.pyc' '$T/plist'"
    check "private deb: files owned by root" "! awk '{print \$2}' '$T/plist' | grep -qv '^root/root\$'"
    check "private deb: no path both packages ship" "! awk '{print \$6}' '$T/plist' | grep -v '/\$' | grep -qxF -f <(awk '{print \$6}' '$T/list' | grep -v '/\$')"
    check "private control: Package jbweb-private" "grep -qxF 'Package: jbweb-private' '$T/pctl/control'"
    check "private control: Version = jbweb's" "grep -qxF 'Version: $VER' '$T/pctl/control'"
    check "private control: Architecture all" "grep -qxF 'Architecture: all' '$T/pctl/control'"
    check "private control: Depends jbweb (= $VER)" "grep -qxF 'Depends: jbweb (= $VER)' '$T/pctl/control'"
    check "private control: Maintainer" "grep -qxF 'Maintainer: elsattchmo <noreply@example.invalid>' '$T/pctl/control'"
    check "private postinst, prerm and postrm executable" "[ -x '$T/pctl/postinst' ] && [ -x '$T/pctl/prerm' ] && [ -x '$T/pctl/postrm' ]"
else
    check "public: no private deb" "[ ! -f '$PDEB' ]"
fi

# a tree without the add-on (a scratch copy with every private/ dir gone; the real ones stay): jbweb's deb only,
# with the same paths as the one built above
X="$T/pub"; mkdir -p "$X/apps" "$X/tools/device"
cp -r "$HERE" "$X/apps/jbweb" && cp "$HERE/../../tools/device/cp0-tune.sh" "$X/tools/device/"
find "$X/apps/jbweb" -depth -type d \( -name private -o -name dist -o -name __pycache__ \) -exec rm -rf {} +
if bash "$X/apps/jbweb/packaging/build-deb.sh" >"$T/pbuild.log" 2>&1; then ok "build-deb.sh without the add-on"; else bad "build-deb.sh without the add-on"; tail -30 "$T/pbuild.log"; fi
check "without the add-on: jbweb's deb only" "[ \"\$(ls '$X/apps/jbweb/dist')\" = 'jbweb_${VER}_all.deb' ]"
check "without the add-on: the very same paths in jbweb's deb" \
    "[ -s '$T/list' ] && diff <(awk '{print \$1, \$6}' '$T/list') <(dpkg-deb -c '$X/apps/jbweb/dist/jbweb_${VER}_all.deb' | awk '{print \$1, \$6}')"

if command -v systemd-analyze >/dev/null 2>&1; then
    sed "s|/usr/bin/jbweb|$T/root/usr/bin/jbweb|" "$T/root/usr/lib/systemd/system/jbwebd.service" >"$T/jbwebd.service"
    systemd-analyze verify "$T/jbwebd.service" >"$T/verify" 2>&1; rc=$?
    cat "$T/verify"
    # jumpboxd.service / the jumpbox group exist only on the device; any other message is a failure
    check "systemd-analyze verify" "! grep -v -e 'jumpboxd.service' -e 'jumpbox' '$T/verify' | grep -q ."
else
    echo "skip systemd-analyze verify (not installed)"
fi

P="$T/ctl/postinst"; PR="$T/ctl/prerm"; PM="$T/ctl/postrm"
check "maintainer scripts executable" "[ -x '$P' ] && [ -x '$PR' ] && [ -x '$PM' ]"
check "postinst: never mentions the password file" "! grep -v '^ *#' '$P' | grep -qi password"

# Run the packaged scripts against stub commands that log their calls (nothing real is touched).
# Env knobs: HAVE_USER (jbweb exists), IN_GROUP (jbweb already in jumpbox), ENABLED (systemctl is-enabled answer).
S="$T/stub"; mkdir -p "$S" "$T/sd"
for c in systemctl systemd-run adduser install touch chmod python3 rm find getent id modprobe udevadm useradd chown sshd mv usermod userdel; do
    cat >"$S/$c" <<EOS
#!/bin/sh
echo "$c \$*" >>"\$LOG"
case "$c \$1 \$2" in
"getent passwd "*) [ "\$HAVE_USER" = 1 ] ;;
"getent group cydnet") [ "\${CYDNET:-1}" = 1 ] ;;
"id -nG jbweb") [ "\$IN_GROUP" = 1 ] && echo "jbweb jumpbox jbbackup cydnet" || echo "jbweb" ;;
"sshd -t ") [ "\${SSHD_OK:-1}" = 1 ] ;;
"systemctl is-enabled "*) [ "\$ENABLED" = 1 ] ;;
*) exit 0 ;;
esac
EOS
    chmod +x "$S/$c"
done
mkdir -p "$T/sshd.d"
for s in postinst prerm postrm; do sed "s|/run/systemd/system|$T/sd|; s|/etc/ssh/sshd_config.d|$T/sshd.d|" "$T/ctl/$s" >"$T/$s"; done
run() {   # run <script> <args...>; env knobs from the caller; output to $T/out, calls to $LOG
    export LOG="$T/log"; : >"$LOG"
    PATH="$S:$PATH" sh "$T/$1" "${@:2}" >"$T/out" 2>&1
}
has()  { grep -qxF "$1" "$T/log"; }
hasn() { ! grep -qF "$1" "$T/log"; }

HAVE_USER=0 IN_GROUP=0 ENABLED=1 run postinst configure; rc=$?
check "first install: exit 0" "[ $rc = 0 ]"
check "first install: adduser system user" \
    "has 'adduser --system --group --no-create-home --home /var/lib/jbweb --shell /usr/sbin/nologin jbweb'"
check "first install: joins group jumpbox" "has 'adduser jbweb jumpbox'"
check "first install: joins group cydnet (the CYD screen socket) when it exists" "has 'adduser jbweb cydnet'"
check "first install: restarts now, nothing deferred" "hasn systemd-run"
check "first install: /etc/jbweb 0750" "has 'install -d -m 0750 -o jbweb -g jbweb /etc/jbweb'"
check "first install: /var/lib/jbweb 0750" "has 'install -d -m 0750 -o jbweb -g jbweb /var/lib/jbweb'"
check "first install: upload 0700" "has 'install -d -m 0700 -o jbweb -g jbweb /var/lib/jbweb/upload'"
check "first install: camera dir 0700" "has 'install -d -m 0700 -o jbweb -g jbweb /var/lib/jbweb/camera'"
check "first install: update log 0644" "has 'touch /var/log/jbweb-update.log' && has 'chmod 0644 /var/log/jbweb-update.log'"
check "first install: compileall" "has 'python3 -m compileall -q /usr/lib/jbweb'"
check "first install: daemon-reload, enable, restart" \
    "has 'systemctl daemon-reload' && has 'systemctl enable jbwebd' && has 'systemctl restart jbwebd'"
check "first install: audio helper enabled for every user" "has 'systemctl --global enable jbweb-audio.service'"
check "first install: shell helper enabled for every user" "has 'systemctl --global enable jbweb-shell.service'"
check "first install: files helper enabled for every user" "has 'systemctl --global enable jbweb-files.service'"
check "first install: uinput loaded after the udev rules reload, and the rule applied"     "has 'udevadm control --reload-rules' && has 'modprobe uinput' && has 'udevadm trigger --name-match=uinput' && [ \$(grep -n 'reload-rules' '$T/log' | cut -d: -f1) -lt \$(grep -n 'modprobe uinput' '$T/log' | cut -d: -f1) ]"
check "first install: usbip-host loaded" "has 'modprobe usbip-host'"
check "first install: jbweb-btd enabled (into bluetooth.service's wants)" "has 'systemctl enable jbweb-btd.service'"
check "first install: account jbbackup, no login shell, home /srv/backups" \
    "has 'useradd --system --user-group --home-dir /srv/backups --no-create-home --shell /usr/sbin/nologin --comment jbweb backup server jbbackup'"
check "first install: jbweb joins group jbbackup" "has 'adduser jbweb jbbackup'"
check "first install: chroot root-owned 0755, files setgid 2770 jbbackup" \
    "has 'install -d -m 0755 -o root -g root /srv/backups' && has 'install -d -m 2770 -o jbbackup -g jbbackup /srv/backups/files'"
check "first install: no sshd drop-in here, so sshd left alone" "hasn 'sshd -t'"
check "first install: password never written" "! grep -qi password '$T/log' && [ ! -s '$T/out' ]"

HAVE_USER=1 IN_GROUP=1 ENABLED=0 run postinst configure 0.1.0; rc=$?
check "upgrade, user disabled it: exit 0" "[ $rc = 0 ]"
check "upgrade: no adduser" "hasn adduser"
check "upgrade: dirs and compileall repeated" "has 'install -d -m 0700 -o jbweb -g jbweb /var/lib/jbweb/upload' && has 'install -d -m 0700 -o jbweb -g jbweb /var/lib/jbweb/camera' && has 'python3 -m compileall -q /usr/lib/jbweb'"
check "upgrade: disabled service stays off" "hasn 'enable jbwebd' && hasn 'restart jbwebd'"
HAVE_USER=1 IN_GROUP=1 ENABLED=1 run postinst configure 0.1.0
check "upgrade, enabled: restart deferred until dpkg lets go (a Shell upgrade survives), not re-enabled" \
    "grep -q '^systemd-run --unit=jbweb-restart-[0-9]* --collect --quiet sh -c .*fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock.* systemctl restart jbwebd;' '$T/log' \
     && ! grep -qx 'systemctl restart jbwebd' '$T/log' && hasn 'enable jbwebd'"
check "upgrade: jbweb already in cydnet, no adduser" "hasn 'adduser jbweb cydnet'"
HAVE_USER=1 IN_GROUP=0 CYDNET=0 ENABLED=1 run postinst configure 0.1.0
check "no cydnet group (no CYD screen installed): not joined" "hasn 'adduser jbweb cydnet' && has 'adduser jbweb jumpbox'"
printf '#!/bin/sh\necho "systemd-run $*" >>"$LOG"; exit 1\n' >"$S/systemd-run"
HAVE_USER=1 IN_GROUP=1 ENABLED=1 run postinst configure 0.1.0; rc=$?
check "upgrade, systemd-run fails: restarts now instead" "[ $rc = 0 ] && grep -q '^systemd-run' '$T/log' && has 'systemctl restart jbwebd'"
printf '#!/bin/sh\necho "systemd-run $*" >>"$LOG"\n' >"$S/systemd-run"
check "upgrade from before 0.5.1: jbweb-btd enabled" "has 'systemctl enable jbweb-btd.service'"
HAVE_USER=1 IN_GROUP=1 ENABLED=1 run postinst configure 0.5.1
check "upgrade from 0.5.1: jbweb-btd left as the user has it" "hasn 'enable jbweb-btd'"
check "upgrade: no useradd" "hasn useradd"
: >"$T/sshd.d/50-jbweb-backup.conf"
HAVE_USER=1 IN_GROUP=1 ENABLED=1 SSHD_OK=1 run postinst configure 0.1.0
check "sshd accepts the drop-in: tested, then reloaded" "has 'sshd -t' && has 'systemctl try-reload-or-restart ssh.service' && [ -f '$T/sshd.d/50-jbweb-backup.conf' ]"
HAVE_USER=1 IN_GROUP=1 ENABLED=1 SSHD_OK=0 run postinst configure 0.1.0; rc=$?
check "sshd rejects it: set aside, never reloaded, pi's ssh untouched" \
    "[ $rc = 0 ] && has 'mv -f $T/sshd.d/50-jbweb-backup.conf $T/sshd.d/50-jbweb-backup.conf.disabled' && hasn try-reload && grep -q 'set aside' '$T/out'"
rm -f "$T/sshd.d/50-jbweb-backup.conf"

printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; case "$1" in daemon-reload|restart) exit 1;; is-*) exit 0;; esac\n' >"$S/systemctl"
printf '#!/bin/sh\nexit 1\n' >"$S/python3"
HAVE_USER=1 IN_GROUP=1 run postinst configure 0.1.0; rc=$?
check "postinst survives failing daemon-reload/restart/compileall" "[ $rc = 0 ]"
rmdir "$T/sd"
HAVE_USER=1 IN_GROUP=1 run postinst configure; rc=$?
check "no systemd (chroot): exit 0, enable only" "[ $rc = 0 ] && has 'systemctl enable jbwebd' && hasn daemon-reload && hasn restart"
run postinst abort-remove
check "postinst: abort-remove is a no-op" "[ ! -s '$T/log' ]"
run postinst abort-upgrade 0.1.1; rc=$?
check "postinst abort-upgrade, no systemd: no-op" "[ $rc = 0 ] && [ ! -s '$T/log' ]"
mkdir "$T/sd"
printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; case "$1" in is-enabled) [ "$ENABLED" = 1 ];; restart) exit 1;; esac\n' >"$S/systemctl"
ENABLED=1 run postinst abort-upgrade 0.1.1; rc=$?
check "postinst abort-upgrade, enabled: restarts the old version (failure ignored)" \
    "[ $rc = 0 ] && grep -q '^systemd-run --unit=jbweb-restart-.* systemctl restart jbwebd; systemctl restart jbweb-btd.service;' '$T/log' && hasn adduser && hasn compileall"
ENABLED=0 run postinst abort-upgrade 0.1.1; rc=$?
check "postinst abort-upgrade, disabled: stays off" "[ $rc = 0 ] && hasn 'restart jbwebd'"
check "postinst abort-upgrade: jbweb-btd back while bluetoothd runs (deferred)" "grep -q '^systemd-run .* systemctl restart jbweb-btd.service;' '$T/log'"

printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; case "$1" in stop) exit 1;; esac\n' >"$S/systemctl"
run prerm remove; rc=$?
check "prerm remove: exit 0 even if stop fails" "[ $rc = 0 ]"
check "prerm remove: stop, drop pycache, disable" \
    "has 'systemctl stop jbwebd' && grep -q '^find /usr/lib/jbweb -name __pycache__' '$T/log' && has 'systemctl disable jbwebd'"
check "prerm remove: audio helper disabled for every user" "has 'systemctl --global disable jbweb-audio.service'"
check "prerm remove: usbipd stopped" "has 'systemctl stop jbweb-usbipd.service'"
check "prerm remove: FTP stopped" "has 'systemctl stop jbweb-ftp.service'"
check "prerm remove: jbweb-btd stopped and disabled" "has 'systemctl stop jbweb-btd.service' && has 'systemctl disable jbweb-btd.service'"
check "prerm remove: shell helper disabled for every user" "has 'systemctl --global disable jbweb-shell.service'"
check "prerm remove: files helper disabled for every user" "has 'systemctl --global disable jbweb-files.service'"
run prerm upgrade 0.1.1
check "prerm upgrade: jbwebd, jbweb-btd and pi's units keep running (a Shell upgrade survives); pycache dropped" \
    "hasn 'stop jbwebd' && hasn 'stop jbweb-btd' && hasn 'user stop' && hasn disable && grep -q __pycache__ '$T/log'"
run prerm failed-upgrade 0.1.1
check "prerm failed-upgrade: no-op" "[ ! -s '$T/log' ]"

printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; exit 1\n' >"$S/systemctl"
run postrm purge; rc=$?
check "postrm purge: config, state, logs, lib, FTP hash removed; jbweb kept; daemon-reload (failure ignored)" \
    "[ $rc = 0 ] && has 'rm -rf /etc/jbweb /var/lib/jbweb /var/lib/jbweb-btd /var/log/jbweb-update.log /usr/lib/jbweb /var/log/jbweb-backup /etc/jbweb-ftp.hash' && has 'systemctl daemon-reload' && hasn 'userdel jbweb'"
check "postrm purge: the backup account goes, its backups stay, sshd reloaded" \
    "has 'userdel jbbackup' && hasn /srv/backups && has 'systemctl try-reload-or-restart ssh.service'"
run postrm remove; rc=$?
check "postrm remove: backup account locked, FTP hash removed, daemon-reload" \
    "[ $rc = 0 ] && [ \"\$(cat '$T/log')\" = \"\$(printf 'usermod -L jbbackup\nrm -f /etc/jbweb-ftp.hash\nsystemctl daemon-reload')\" ]"
for a in upgrade abort-install; do
    run postrm $a; rc=$?
    check "postrm $a: no-op" "[ $rc = 0 ] && [ ! -s '$T/log' ]"
done
rmdir "$T/sd"
run postrm remove; rc=$?
check "postrm remove, no systemd: no daemon-reload" "[ $rc = 0 ] && hasn daemon-reload"

if [ -d "$HERE/jbweb/private" ]; then   # jbweb-private's scripts: jbwebd restarts onto (or off) the add-on
    mkdir -p "$T/sd"
    for c in systemctl systemd-run python3 find; do
        printf '#!/bin/sh\necho "%s $*" >>"$LOG"\ncase "%s $1" in "systemctl is-enabled") [ "$ENABLED" = 1 ];; esac\n' "$c" "$c" >"$S/$c"
    done
    for s in postinst prerm postrm; do sed "s|/run/systemd/system|$T/sd|" "$T/pctl/$s" >"$T/p$s"; done
    deferred="grep -q '^systemd-run --unit=jbweb-restart-[0-9]* --collect --quiet sh -c .*fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock.* systemctl restart jbwebd;' '$T/log'"
    ENABLED=1 run ppostinst configure; rc=$?
    check "private postinst: add-on compiled, jbwebd restart deferred until dpkg lets go" \
        "[ $rc = 0 ] && has 'python3 -m compileall -q /usr/lib/jbweb/jbweb/private' && $deferred && ! grep -qx 'systemctl restart jbwebd' '$T/log'"
    ENABLED=1 run ppostinst abort-upgrade 0.8.0; rc=$?
    check "private postinst abort-upgrade: jbwebd restarts onto the old add-on" "[ $rc = 0 ] && $deferred && hasn compileall"
    ENABLED=0 run ppostinst configure; rc=$?
    check "private postinst: a disabled jbwebd stays off" "[ $rc = 0 ] && hasn restart"
    ENABLED=1 run ppostinst abort-remove; rc=$?
    check "private postinst abort-remove: no-op" "[ $rc = 0 ] && [ ! -s '$T/log' ]"
    printf '#!/bin/sh\necho "systemd-run $*" >>"$LOG"; exit 1\n' >"$S/systemd-run"
    ENABLED=1 run ppostinst configure; rc=$?
    check "private postinst, systemd-run fails: restarts now instead" "[ $rc = 0 ] && has 'systemctl restart jbwebd'"
    printf '#!/bin/sh\necho "systemd-run $*" >>"$LOG"\n' >"$S/systemd-run"
    for a in remove upgrade; do
        run pprerm $a; rc=$?
        check "private prerm $a: the add-on's bytecode dropped, jbwebd left running" \
            "[ $rc = 0 ] && grep -q '^find /usr/lib/jbweb/jbweb/private -name __pycache__' '$T/log' && hasn systemctl"
    done
    ENABLED=1 run ppostrm remove; rc=$?
    check "private postrm remove: jbwebd restart deferred (it still holds the add-on)" "[ $rc = 0 ] && $deferred"
    for a in purge upgrade abort-install; do
        ENABLED=1 run ppostrm $a; rc=$?
        check "private postrm $a: no-op" "[ $rc = 0 ] && [ ! -s '$T/log' ]"
    done
    printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; exit 1\n' >"$S/systemctl"
    ENABLED=1 run ppostrm remove; rc=$?
    check "private postrm remove, jbweb gone too (jbwebd unknown): exit 0, nothing restarted" "[ $rc = 0 ] && hasn systemd-run"
    rmdir "$T/sd"
    ENABLED=1 run ppostinst configure; rc=$?
    check "private postinst, no systemd (chroot): exit 0, compiled, no restart" "[ $rc = 0 ] && has 'python3 -m compileall -q /usr/lib/jbweb/jbweb/private' && hasn systemd-run && hasn restart"
    ENABLED=1 run ppostrm remove; rc=$?
    check "private postrm, no systemd (chroot): exit 0, no restart" "[ $rc = 0 ] && hasn systemd-run && hasn restart"
fi

[ "$fails" = 0 ] && echo "all packaging checks passed" || echo "$fails packaging check(s) failed"
exit "$fails"
