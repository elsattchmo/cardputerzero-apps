#!/usr/bin/env bash
# Builds the .deb and checks its contents and maintainer scripts. Run from apps/jumpbox in WSL.
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
PK="$HERE/packaging"
VER="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$HERE/app-builder.json" | head -1)"   # the one version source
DEB="$HERE/dist/jumpbox_${VER}_arm64.deb"
PDEB="$HERE/dist/jumpbox-private_${VER}_arm64.deb"   # built only where src/private exists
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }

for s in build-deb.sh postinst prerm postrm jumpbox-fw; do check "bash -n $s" "bash -n '$PK/$s'"; done
for s in postinst prerm postrm jumpbox-fw; do check "sh -n $s" "sh -n '$PK/$s'"; done
if [ -d "$PK/private" ]; then   # jumpbox-private's scripts (the add-on's tree only)
    for s in postinst postrm; do check "sh -n private/$s" "sh -n '$PK/private/$s'"; done
fi

U="$PK/jumpboxd.service"
for l in 'User=jumpbox' 'Group=jumpbox' \
         'AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE' \
         'CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE' \
         'RuntimeDirectory=jumpbox' 'RuntimeDirectoryMode=0751' 'RuntimeDirectoryPreserve=restart' 'StateDirectory=jumpbox' \
         'ConfigurationDirectory=jumpbox' 'Restart=on-failure' 'RestartSec=5' 'StartLimitBurst=5' \
         'StartLimitIntervalSec=60' 'NoNewPrivileges=yes' 'ProtectSystem=strict' \
         'ReadWritePaths=/etc/jumpbox' 'ProtectHome=yes' 'PrivateTmp=yes' 'ProtectControlGroups=yes'          'RestrictSUIDSGID=yes' 'LockPersonality=yes' 'KillMode=mixed' 'TimeoutStopSec=60' \
         'SupplementaryGroups=systemd-journal' \
         'ExecStart=/usr/sbin/jumpboxd --etc /etc/jumpbox --var /var/lib/jumpbox --run /run/jumpbox'; do
    check "unit: $l" "grep -qxF '$l' '$U'"
done
# the tmpfiles rule (group jumpbox may write the governor) applied as root before each start: cpufreq may
# appear after systemd-tmpfiles-setup at boot; "-" so a box without cpufreq still starts
check "unit: ExecStartPre tmpfiles" "grep -qxF 'ExecStartPre=-+/usr/bin/systemd-tmpfiles --create jumpbox-cpufreq.conf' '$U'"
check "tmpfiles rule" "[ \"\$(cat '$PK/jumpbox-cpufreq.conf')\" = \"\$(printf 'z /sys/devices/system/cpu/cpufreq/policy*/scaling_governor 0664 root jumpbox -\\nz /sys/class/rfkill/rfkill*/soft 0664 root jumpbox -')\" ]"
# a bluetooth rfkill node that appears after jumpboxd starts: udev gives group jumpbox its soft, as tmpfiles does at start
check "udev rfkill rule" "grep -qxF 'ACTION==\"add\", SUBSYSTEM==\"rfkill\", ATTR{type}==\"bluetooth\", RUN+=\"/bin/chgrp jumpbox /sys%p/soft\", RUN+=\"/bin/chmod 0664 /sys%p/soft\"' '$PK/71-jumpbox-rfkill.rules'"
check "unit: no ProtectKernelTunables (sysctl writes /proc/sys/net)" "! grep -q '^ProtectKernelTunables' '$U'"
check "dnsmasq drop-in is exactly two lines" \
    "[ \"\$(cat '$PK/dnsmasq-jumpbox.conf')\" = \"\$(printf 'bind-dynamic\nexcept-interface=ap0')\" ]"
for a in network-control settings.modify.system wifi.share.protected wifi.share.open wifi.scan enable-disable-wifi; do
    check "polkit: $a" "grep -qF '\"org.freedesktop.NetworkManager.$a\"' '$PK/50-jumpbox.rules'"
done
check "polkit: only user jumpbox" "grep -qF 'subject.user == \"jumpbox\"' '$PK/50-jumpbox.rules' && [ \$(grep -c subject.user '$PK/50-jumpbox.rules') = 1 ]"

# the web address's name: the setting when it is a plain label, else the hostname; a hostile jumpbox.conf changes nothing else
N="$T/names"; mkdir -p "$N/bin" "$N/d"
printf '#!/bin/sh\necho "$*" >>"%s/bus"; case "$*" in *GetHostName) echo "s \\"cp0\\"";; esac\n' "$N" >"$N/bin/busctl"; chmod +x "$N/bin/busctl"
names() { rm -f "$N/bus"; printf 'psk=x\nweb_name=%s\n' "$1" >"$N/conf"; PATH="$N/bin:$PATH" NAMES_CONF="$N/conf" NAMES_DIR="$N/d" NAMES_HOST=CP0.lan sh "$PK/jumpbox-names"; }
names ''
check "names: unset -> the hostname, avahi left alone" "grep -qxF 'interface-name=cp0.local,ap0' '$N/d/jumpbox-names.conf' && ! grep -q SetHostName '$N/bus'"
names van
check "names: set -> avahi and the hotspot's DNS" "grep -qxF 'local=/van.local/' '$N/d/jumpbox-names.conf' && ! grep -q cp0 '$N/d/jumpbox-names.conf' && grep -q 'SetHostName s van\$' '$N/bus'"
names 'a/b,eth0;x'
check "names: a bad name -> the hostname" "grep -qxF 'interface-name=cp0.local,ap0' '$N/d/jumpbox-names.conf' && [ \$(wc -l <'$N/d/jumpbox-names.conf') = 4 ]"

rm -f "$DEB" "$PDEB"
if bash "$PK/build-deb.sh" >"$T/build.log" 2>&1; then ok "build-deb.sh"; else bad "build-deb.sh"; tail -30 "$T/build.log"; fi
check "deb exists" "[ -f '$DEB' ]"
dpkg-deb -c "$DEB" >"$T/list" 2>/dev/null
for p in ./usr/sbin/jumpboxd ./usr/share/APPLaunch/bin/jumpbox ./usr/lib/systemd/system/jumpboxd.service \
         ./usr/share/polkit-1/rules.d/50-jumpbox.rules ./etc/dnsmasq.d/jumpbox.conf \
         ./etc/sysctl.d/90-jumpbox-zram.conf ./usr/share/APPLaunch/applications/jumpbox.desktop \
         ./usr/share/APPLaunch/share/images/jumpbox.png ./usr/lib/tmpfiles.d/jumpbox-cpufreq.conf ./usr/lib/udev/rules.d/71-jumpbox-rfkill.rules \
         ./usr/lib/systemd/system/cp0-guard.service ./usr/lib/systemd/system/cp0-sftp.service \
         ./usr/share/jumpbox/cp0-sftp.conf ./usr/sbin/jumpbox-fw ./usr/lib/jumpbox/jumpbox-names ./usr/lib/systemd/system/jumpbox-names.service ./usr/lib/systemd/system/jumpbox-names.path ./etc/ssh/sshd_config.d/40-cp0-harden.conf \
         ./usr/share/doc/jumpbox/README.md ./usr/share/doc/jumpbox/copyright; do
    check "deb has $p" "grep -qE ' $p\$' '$T/list'"
done
# sshd hardening for 22, exactly; the 2222 listener: jbbackup only, SFTP only, chrooted, the same host keys
H="$PK/40-cp0-harden.conf"
check "harden: exactly these settings" "[ \"\$(grep -v '^#' '$H')\" = \"\$(printf 'PermitRootLogin no\nAllowUsers pi jbbackup\nMaxAuthTries 3\nLoginGraceTime 20\nMaxStartups 5:50:20\nClientAliveInterval 60\nX11Forwarding no')\" ]"
check "harden: password login not touched" "! grep -qi '^PasswordAuthentication' '$H'"
F="$PK/cp0-sftp.conf"
for l in 'Port 2222' 'AllowUsers jbbackup' 'ChrootDirectory /srv/backups' 'ForceCommand internal-sftp -d /files -u 0002' \
         'Subsystem sftp internal-sftp' 'PermitRootLogin no' 'PermitTTY no' 'DisableForwarding yes' 'MaxAuthTries 3' \
         'HostKey /etc/ssh/ssh_host_ed25519_key' 'PidFile /run/cp0-sftp.pid'; do
    check "sftp conf: $l" "grep -qxF '$l' '$F'"
done
check "sftp conf: one Port, one AllowUsers, no Match" "[ \$(grep -c '^Port' '$F') = 1 ] && [ \$(grep -c '^AllowUsers' '$F') = 1 ] && ! grep -q '^Match' '$F'"
for l in 'ExecStartPre=/usr/sbin/sshd -t -f /usr/share/jumpbox/cp0-sftp.conf' \
         'ExecStart=/usr/sbin/sshd -D -f /usr/share/jumpbox/cp0-sftp.conf' 'RuntimeDirectoryPreserve=yes' \
         'ConditionPathIsDirectory=/srv/backups/files'; do
    check "cp0-sftp unit: $l" "grep -qxF '$l' '$PK/cp0-sftp.service'"
done
for l in 'DefaultDependencies=no' 'Before=network-pre.target shutdown.target' 'Wants=network-pre.target' \
         'ExecStart=/usr/sbin/jumpbox-fw boot' 'WantedBy=sysinit.target'; do
    check "cp0-guard unit: $l" "grep -qxF \"$l\" '$PK/cp0-guard.service'"
done
check "deb: no zram-generator config (rpi-swap zram already active)" "! grep -q zram-generator '$T/list'"
check "deb: files owned by root" "! awk '{print \$2}' '$T/list' | grep -qv '^root/root\$'"
check "deb: no add-ons in it" "! grep -q '/usr/lib/jumpbox/plugins' '$T/list'"

# the add-ons' package: with src/private, the add-ons only, for this exact jumpbox; without it, none at all
if [ -d "$HERE/src/private" ]; then
    check "private deb exists" "[ -f '$PDEB' ]"
    dpkg-deb -c "$PDEB" >"$T/plist" 2>/dev/null
    dpkg-deb -e "$PDEB" "$T/pctl" 2>/dev/null
    check "private deb: add-ons in the plugin dir" "grep -qE ' ./usr/lib/jumpbox/plugins/[^/]+\.so\$' '$T/plist'"
    check "private deb: no screen add-ons (the Mesh tab is gone)" "! grep -q 'plugins/screen' '$T/plist'"
    check "private deb: nothing but the plugin dirs and its docs" "! awk '{print \$6}' '$T/plist' | grep -vxE '\./|\./usr/|\./usr/lib/|\./usr/lib/jumpbox/|\./usr/lib/jumpbox/plugins/|\./usr/lib/jumpbox/plugins/(screen/)?[^/]+\.so|\./usr/lib/jumpbox/plugins/screen/|\./usr/share/(doc/(jumpbox-private/(README\.md|copyright)?)?)?' | grep -q ."
    for p in ./usr/share/doc/jumpbox-private/README.md ./usr/share/doc/jumpbox-private/copyright; do
        check "private deb has $p" "grep -qE ' $p\$' '$T/plist'"
    done
    check "private control: Maintainer" "grep -qxF 'Maintainer: elsattchmo <noreply@example.invalid>' '$T/pctl/control'"
    check "private deb: files owned by root" "! awk '{print \$2}' '$T/plist' | grep -qv '^root/root\$'"
    check "private control: Package jumpbox-private" "grep -qxF 'Package: jumpbox-private' '$T/pctl/control'"
    check "private control: Version = jumpbox's" "grep -qxF 'Version: $VER' '$T/pctl/control'"
    check "private control: Depends jumpbox (= $VER)" "grep -qxF 'Depends: jumpbox (= $VER)' '$T/pctl/control'"
    check "private postinst and postrm executable" "[ -x '$T/pctl/postinst' ] && [ -x '$T/pctl/postrm' ]"
    dpkg-deb -x "$PDEB" "$T/proot"
    check "add-ons are aarch64" "! file '$T/proot/usr/lib/jumpbox/plugins/'*.so | grep -qv aarch64"
else
    check "public: no private deb" "[ ! -f '$PDEB' ]"
    dpkg-deb -x "$DEB" "$T/pub" && dpkg-deb -e "$DEB" "$T/pub/DEBIAN"
    # the export's never-exported strings (not in the public tree itself: there, nothing to check against)
    PS="${PRIVATE_STRINGS:-$HERE/../../tools/export/private-strings.txt}"
    if [ -f "$PS" ]; then
        grep -v '^#' "$PS" | grep . >"$T/words"
        check "public deb: none of the private strings in it (README and copyright included)" "! grep -rqiaF -f '$T/words' '$T/pub'"
    else
        echo "skip the private-strings check (no tools/export/private-strings.txt here)"
    fi
fi

dpkg-deb -x "$DEB" "$T/root" && dpkg-deb -e "$DEB" "$T/ctl"
check "jumpboxd is aarch64" "file '$T/root/usr/sbin/jumpboxd' | grep -q aarch64"
check "jumpbox is aarch64" "file '$T/root/usr/share/APPLaunch/bin/jumpbox' | grep -q aarch64"
# verify the packaged unit, pointing ExecStart at the staged binary; any message counts as failure
sed "s|/usr/sbin/jumpboxd|$T/root/usr/sbin/jumpboxd|" "$T/root/usr/lib/systemd/system/jumpboxd.service" >"$T/jumpboxd.service"
systemd-analyze verify "$T/jumpboxd.service" >"$T/verify" 2>&1; rc=$?
cat "$T/verify"
check "systemd-analyze verify" "[ $rc = 0 ] && [ ! -s '$T/verify' ]"
sed "s|/usr/sbin/jumpbox-fw|$T/root/usr/sbin/jumpbox-fw|" "$T/root/usr/lib/systemd/system/cp0-guard.service" >"$T/cp0-guard.service"
systemd-analyze verify "$T/cp0-guard.service" >"$T/verify" 2>&1; rc=$?
cat "$T/verify"
check "systemd-analyze verify cp0-guard" "[ $rc = 0 ] && [ ! -s '$T/verify' ]"
# the guard binary's own output is what the unit pipes into nft (checked here by nft when WSL has it, as root)
if [ "$(id -u)" = 0 ] && command -v nft >/dev/null && [ -x "${HOST_BUILD:-/root/build/fw}/jumpboxd" ]; then
    check "jumpboxd --guard-rules | nft -c -f -" "'${HOST_BUILD:-/root/build/fw}/jumpboxd' --guard-rules | nft -c -f -"
fi
check "control Version = app-builder.json" "grep -qxF 'Version: $VER' '$T/ctl/control'"
check "jumpbox binary carries the same version (--version string)" "grep -qa 'jumpbox $VER' '$T/root/usr/share/APPLaunch/bin/jumpbox'"
check "control Depends" "grep -qxF 'Depends: libc6, network-manager, nftables, polkitd, iw' '$T/ctl/control'"
check "control Maintainer" "grep -qxF 'Maintainer: elsattchmo <noreply@example.invalid>' '$T/ctl/control'"
# the shipped licences: a sentence from each, not just its label
for w in 'Required Notice: Copyright (c) 2026 elsattchmo' 'Copyright (c) Project Nayuki. (MIT License)' \
         'Permission is hereby granted, free of charge, to any person obtaining a copy of' \
         'DejaVu changes are in the public domain' 'The Font Software may be sold as part of a larger software package'; do
    check "deb copyright: $w" "grep -qF '$w' '$T/root/usr/share/doc/jumpbox/copyright'"
done
check "deb README is the public one (this version's install line)" "grep -qF 'jumpbox_${VER}_arm64.deb' '$T/root/usr/share/doc/jumpbox/README.md'"
P="$T/ctl/postinst"; R="$T/ctl/prerm"; M="$T/ctl/postrm"
check "maintainer scripts executable" "[ -x '$P' ] && [ -x '$R' ] && [ -x '$M' ]"
check "postinst: never writes jumpbox.conf" "! grep -q 'jumpbox.conf' '$P'"
check "postinst: never restarts pi's user manager" "! grep -q 'user@' '$P'"

# Run the packaged scripts against stub commands that log their calls. Env knobs:
# HAVE_USER (jumpbox exists), IN_GROUP (pi already in group), ACTIVE / ENABLED (systemctl answers).
S="$T/stub"; mkdir -p "$S" "$T/sd"
for c in systemctl adduser usermod install sysctl pkill rm getent id tailscale sshd nft jumpbox-fw; do
    cat >"$S/$c" <<EOS
#!/bin/sh
echo "$c \$*" >>"\$LOG"
case "$c \$1 \$2" in
"getent passwd jumpbox") [ "\$HAVE_USER" = 1 ] ;;
"getent passwd pi") [ "\$NO_PI" != 1 ] ;;
"sshd -t "*) [ "\$SSHD_BAD" != 1 ] ;;
"jumpbox-fw load "*) [ "\$FW_LOAD_FAIL" != 1 ] ;;
"id -nG pi") [ "\$IN_GROUP" = 1 ] && echo "pi adm jumpbox" || echo "pi adm" ;;
"id -nG jumpbox") [ "\$IN_GROUP" = 1 ] && echo "jumpbox i2c" || echo "jumpbox" ;;
"tailscale debug prefs") [ "\$OPERATOR" = 1 ] && echo '  "OperatorUser": "pi",' ;;
"systemctl is-active "*) [ "\$ACTIVE" = 1 ] ;;
"systemctl is-enabled "*) [ "\$ENABLED" = 1 ] ;;
*) exit 0 ;;
esac
EOS
    chmod +x "$S/$c"
done
HF="$T/40-cp0-harden.conf"   # the shipped sshd drop-in, here
sed -e "s|/run/systemd/system|$T/sd|" -e "s|^SSHD=/usr/sbin/sshd|SSHD=$S/sshd|" \
    -e "s|^HARDEN=/etc/ssh/sshd_config.d/40-cp0-harden.conf|HARDEN=$HF|" -e "s|^JBFW=/usr/sbin/jumpbox-fw|JBFW=$S/jumpbox-fw|" \
    "$P" >"$T/postinst"; sed "s|/run/systemd/system|$T/sd|" "$R" >"$T/prerm"; cp "$M" "$T/postrm"
run() {   # run <script> <args...>; env knobs from the caller; output to $T/out, calls to $LOG
    export LOG="$T/log"; : >"$LOG"
    PATH="$S:$PATH" sh "$T/$1" "${@:2}" >"$T/out" 2>&1
}
has()  { grep -qxF "$1" "$T/log"; }
hasn() { ! grep -qF "$1" "$T/log"; }

HAVE_USER=0 IN_GROUP=0 ACTIVE=1 ENABLED=1 run postinst configure; rc=$?
check "first install: exit 0" "[ $rc = 0 ]"
check "first install: adduser" "has 'adduser --system --group --no-create-home jumpbox'"
check "first install: pi joins group" "has 'usermod -aG jumpbox pi'"
check "first install: reboot note" "grep -qxF 'JumpBox: reboot once so user pi joins group jumpbox' '$T/out'"
check "first install: /etc/jumpbox 0750" "has 'install -d -m 0750 -o jumpbox -g jumpbox /etc/jumpbox'"
check "first install: sysctl" "has 'sysctl -q -p /etc/sysctl.d/90-jumpbox-zram.conf'"
check "first install: dnsmasq restarted (active)" "has 'systemctl restart dnsmasq'"
check "first install: enable" "has 'systemctl enable jumpboxd'"
check "first install: start" "has 'systemctl restart jumpboxd'"
check "first install: jumpbox joins group i2c" "has 'usermod -aG i2c jumpbox'"
check "first install: jumpbox is the Tailscale operator" "has 'tailscale set --operator=jumpbox'"
check "first install: no audio/input groups" "hasn 'aG audio' && hasn 'aG input'"
check "first install: APPLaunch pkill" "has 'pkill -f /usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch'"
check "first install: guard and 2222 listener enabled" "has 'systemctl enable cp0-guard cp0-sftp'"
check "first install: guard started (not restarted) before jumpboxd's restart" \
    "[ \$(grep -nxF 'systemctl start cp0-guard' '$T/log' | cut -d: -f1) -lt \$(grep -nxF 'systemctl restart jumpboxd' '$T/log' | cut -d: -f1) ] && hasn 'restart cp0-guard'"
check "first install: 2222 listener started" "has 'systemctl restart cp0-sftp'"
check "first install: no drop-in here, no ssh reload" "hasn 'reload ssh' && hasn 'sshd -t'"

# the sshd drop-in: checked (pi exists, sshd -t passes) before ssh is reloaded; else set aside, never reloaded
echo 'AllowUsers pi jbbackup' >"$HF"
HAVE_USER=1 IN_GROUP=1 ACTIVE=1 ENABLED=1 run postinst configure 0.3.5; rc=$?
check "harden ok: sshd -t, then reload ssh" "[ $rc = 0 ] && has 'sshd -t' && has 'systemctl reload ssh' && [ -f '$HF' ] && [ ! -s '$T/out' ]"
check "upgrade from 0.3.5: guard and 2222 listener enabled" "has 'systemctl enable cp0-guard cp0-sftp'"
HAVE_USER=1 IN_GROUP=1 ACTIVE=1 ENABLED=1 SSHD_BAD=1 run postinst configure 0.3.6; rc=$?
check "harden rejected: set aside, no reload, said so" \
    "[ $rc = 0 ] && [ ! -f '$HF' ] && [ -f '$HF.disabled' ] && hasn 'reload ssh' && grep -q 'sshd hardening set aside' '$T/out'"
check "upgrade from 0.3.6: units not re-enabled" "hasn 'enable cp0-guard'"
mv "$HF.disabled" "$HF"
HAVE_USER=1 IN_GROUP=1 ACTIVE=1 ENABLED=1 NO_PI=1 run postinst configure 0.3.6; rc=$?
check "harden without user pi: set aside before sshd would shut everyone out" \
    "[ $rc = 0 ] && [ -f '$HF.disabled' ] && hasn 'reload ssh'"
rm -f "$HF" "$HF.disabled"

# an upgrade just checks and loads the new guard (before jumpboxd restarts): never armed, nothing to confirm
HAVE_USER=1 IN_GROUP=1 ACTIVE=1 ENABLED=1 run postinst configure 0.3.8; rc=$?
check "upgrade: guard loaded by jumpbox-fw load, never armed" \
    "[ $rc = 0 ] && has 'jumpbox-fw load' && hasn 'jumpbox-fw arm' && hasn 'jumpbox-fw changed' && has 'systemctl start cp0-guard'"
check "upgrade: loaded before jumpboxd's restart" \
    "[ \$(grep -nxF 'jumpbox-fw load' '$T/log' | cut -d: -f1) -lt \$(grep -nxF 'systemctl restart jumpboxd' '$T/log' | cut -d: -f1) ]"
check "upgrade: no confirm instruction" "! grep -q 'confirm' '$T/out' && ! grep -q 'Firewall changed' '$T/out'"
check "first install: jumpboxd's state dir made for jumpbox-fw" "has 'install -d -m 0700 -o jumpbox -g jumpbox /var/lib/jumpbox'"
HAVE_USER=1 IN_GROUP=1 ACTIVE=1 ENABLED=1 FW_LOAD_FAIL=1 run postinst configure 0.3.8; rc=$?
check "load refused by nft -c: exit 0, said so" "[ $rc = 0 ] && grep -q 'did not pass nft' '$T/out'"

# ---- jumpbox-fw itself: arm, confirm (by root or by jumpboxd's `fw confirm`), revert by timer or reboot ----
W="$T/fw"; FV="$W/var"; FS="$W/stub"; mkdir -p "$FV" "$FS"
cat >"$FS/nft" <<'EOS'
#!/bin/sh
echo "nft $*" >>"$LOG"
case "$1" in
list) [ "$HAVE_OLD" = 1 ] && echo "table inet cp0_guard { # old }" ;;
-c) [ "$NFT_CHECK_FAIL" != 1 ] ;;
-f) [ "$2" = - ] && cat >"$W/loaded" ; [ "$NFT_FAIL" != 1 ] ;;
esac
EOS
printf '#!/bin/sh\necho "systemd-run $*" >>"$LOG"; [ "$RUN_FAIL" != 1 ]\n' >"$FS/systemd-run"
printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"\n' >"$FS/systemctl"
printf '#!/bin/sh\necho "table inet cp0_guard { # v$RULESV }"\n' >"$FS/jumpboxd"
chmod +x "$FS"/*
fw() {   # fw <args>: jumpbox-fw against $FV, output in $T/out, calls in $LOG
    export LOG="$T/log" W; : >"$LOG"
    PATH="$FS:$PATH" JUMPBOX_VAR="$FV" JUMPBOX_JBD="$FS/jumpboxd" JUMPBOX_HARDEN="$W/h.conf" JUMPBOX_FW="$PK/jumpbox-fw" \
        sh "$PK/jumpbox-fw" "$@" >"$T/out" 2>&1
}
export RULESV=1 HAVE_OLD=1
echo 'AllowUsers pi jbbackup' >"$W/h.conf"
fw changed; check "fw: a first install is changed" "[ $? = 0 ]"
fw arm 300; rc=$?
check "fw arm: old table saved, new loaded, timer set" \
    "[ $rc = 0 ] && has 'nft list table inet cp0_guard' && has 'nft -f $FV/fw-pending.rules' && grep -q '# old' '$FV/fw-prev.nft' && grep -q 'systemd-run --quiet --unit=jumpbox-fw-revert --on-active=300 --timer-property=AccuracySec=1s $PK/jumpbox-fw expire' '$T/log'"
check "fw arm: deadline about 300 s ahead" "[ \$((\$(cat '$FV/fw-armed') - \$(date +%s))) -ge 298 ] && [ \$((\$(cat '$FV/fw-armed') - \$(date +%s))) -le 300 ]"
fw status; check "fw status: armed" "grep -qE '^armed (29[89]|300)\$' '$T/out'"
fw expire; rc=$?
check "fw expire unconfirmed: old table back, drop-in set aside, ssh reloaded, held" \
    "[ $rc = 0 ] && has 'nft delete table inet cp0_guard' && has 'nft -f $FV/fw-prev.nft' && [ -f '$W/h.conf.disabled' ] && [ ! -f '$W/h.conf' ] && has 'systemctl reload ssh' && [ -f '$FV/fw-hold' ] && [ ! -f '$FV/fw-armed' ]"
fw status; check "fw status: reverted" "grep -qx reverted '$T/out'"
fw changed; check "fw: after a revert it is changed (re-armed by the next install)" "[ $? = 0 ]"
mv "$W/h.conf.disabled" "$W/h.conf"
fw arm 300; fw confirm; rc=$?
check "fw confirm: kept, timer stopped, hold gone" \
    "[ $rc = 0 ] && grep -q confirmed '$T/out' && has 'systemctl stop jumpbox-fw-revert.timer' && [ -f '$FV/fw-ok.rules' ] && [ -f '$FV/fw-ok.harden' ] && [ ! -f '$FV/fw-armed' ] && [ ! -f '$FV/fw-hold' ]"
fw changed; check "fw: confirmed = unchanged" "[ $? = 1 ]"
fw expire; check "fw expire after confirm: nothing undone" "hasn 'delete table' && [ -f '$W/h.conf' ]"
fw confirm; check "fw confirm with nothing armed: exit 1" "[ $? = 1 ] && grep -q 'nothing to confirm' '$T/out'"
RULESV=2 fw changed; check "fw: a new guard version is changed" "[ $? = 0 ]"
# jumpboxd's `fw confirm` (jbweb's button): fw-confirmed = fw-armed; the timer then promotes
RULESV=2 fw arm 300; cp "$FV/fw-armed" "$FV/fw-confirmed"
RULESV=2 fw expire; check "fw expire after jumpboxd's confirm: promoted, not reverted" \
    "hasn 'delete table' && grep -q 'v2' '$FV/fw-ok.rules' && [ ! -f '$FV/fw-armed' ]"
# rebooted inside the window: boot reverts instead of loading; next boot (held) loads nothing
RULESV=3 fw arm 300; RULESV=3 fw boot; rc=$?
check "fw boot inside an unconfirmed window: reverted, not loaded" \
    "[ $rc = 0 ] && has 'nft delete table inet cp0_guard' && hasn 'nft -f -' && [ -f '$FV/fw-hold' ]"
rm -f "$W/loaded"; RULESV=3 fw boot
check "fw boot while held: nothing loaded" "hasn 'nft -f' && [ ! -f '$W/loaded' ]"
RULESV=3 fw arm 300; RULESV=3 fw confirm; RULESV=3 fw boot
check "fw boot confirmed: the guard is loaded" "has 'nft -f -' && grep -q 'v3' '$W/loaded'"
# first install (no old table): a revert leaves no guard at all; a drop-in already confirmed stays
rm -f "$FV"/fw-*; HAVE_OLD=0 RULESV=4 fw arm 300; cp "$W/h.conf" "$FV/fw-ok.harden"
HAVE_OLD=0 fw revert
check "fw revert, first install: table deleted, nothing restored, confirmed drop-in kept" \
    "has 'nft delete table inet cp0_guard' && hasn 'nft -f' && [ -f '$W/h.conf' ] && hasn 'reload ssh'"
# the new guard does not load: nothing armed, nothing to revert
rm -f "$FV"/fw-*; NFT_FAIL=1 fw arm 300; rc=$?
check "fw arm, nft rejects: exit 1, not armed, no timer" "[ $rc = 1 ] && [ ! -f '$FV/fw-armed' ] && hasn systemd-run"
# load: checked, loaded, any arm or hold cleared; refused by nft -c: the old guard stays
rm -f "$FV"/fw-*; RULESV=5 fw arm 300; : >"$FV/fw-hold"; RULESV=5 fw load; rc=$?
check "fw load: checked then loaded, arm and hold cleared, recorded" \
    "[ $rc = 0 ] && has 'nft -c -f $FV/fw-new.rules' && has 'nft -f $FV/fw-new.rules' && [ ! -f '$FV/fw-armed' ] && [ ! -f '$FV/fw-hold' ] && grep -q v5 '$FV/fw-ok.rules' && has 'systemctl stop jumpbox-fw-revert.timer'"
RULESV=6 NFT_CHECK_FAIL=1 fw load; rc=$?
check "fw load, nft -c refuses: exit 1, nothing loaded" "[ $rc = 1 ] && hasn 'nft -f $FV/fw-new.rules' && grep -q v5 '$FV/fw-ok.rules' && grep -q 'old one stays' '$T/out'"
# no systemd-run: a detached sleep reverts instead
rm -f "$FV"/fw-*; RUN_FAIL=1 fw arm 1; sleep 3
check "fw arm without systemd-run: the fallback still reverts" "[ -f '$FV/fw-hold' ] && [ ! -f '$FV/fw-armed' ]"

if [ -d "$HERE/src/private" ]; then   # jumpbox-private's postinst: the guard reloaded, then jumpboxd and the screen app
    sed -e "s|/run/systemd/system|$T/sd|" -e "s|JBFW=/usr/sbin/jumpbox-fw|JBFW=$S/jumpbox-fw|" "$T/pctl/postinst" >"$T/ppostinst"
    ENABLED=1 run ppostinst configure 0.3.16; rc=$?
    check "private postinst: guard loaded before jumpboxd restarts, APPLaunch restarted" \
        "[ $rc = 0 ] && [ \$(grep -nxF 'jumpbox-fw load' '$T/log' | cut -d: -f1) -lt \$(grep -nxF 'systemctl restart jumpboxd' '$T/log' | cut -d: -f1) ] && has 'pkill -f /usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch'"
    ENABLED=0 run ppostinst configure; rc=$?
    check "private postinst: jumpboxd disabled stays off" "[ $rc = 0 ] && hasn 'restart jumpboxd' && hasn 'jumpbox-fw load'"
    run ppostinst abort-upgrade 0.3.16
    check "private postinst: non-configure is a no-op" "[ ! -s '$T/log' ]"
    sed -e "s|/run/systemd/system|$T/sd|" -e "s|JBFW=/usr/sbin/jumpbox-fw|JBFW=$S/jumpbox-fw|" "$T/pctl/postrm" >"$T/ppostrm"
    for a in remove purge; do
        ENABLED=1 run ppostrm $a; rc=$?
        check "private postrm $a: guard reloaded before jumpboxd restarts, APPLaunch restarted"             "[ $rc = 0 ] && [ \$(grep -nxF 'jumpbox-fw load' '$T/log' | cut -d: -f1) -lt \$(grep -nxF 'systemctl restart jumpboxd' '$T/log' | cut -d: -f1) ] && has 'pkill -f /usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch'"
    done
    run ppostrm upgrade 0.3.16
    check "private postrm upgrade: no-op" "[ ! -s '$T/log' ]"
fi

HAVE_USER=1 IN_GROUP=1 ACTIVE=0 ENABLED=0 run postinst configure 0.1.0; rc=$?
check "upgrade, user disabled it: exit 0" "[ $rc = 0 ]"
check "upgrade: no adduser/usermod/reboot note" "hasn adduser && hasn usermod && [ ! -s '$T/out' ]"
HAVE_USER=1 IN_GROUP=1 OPERATOR=1 run postinst configure 0.1.0
check "upgrade: an operator already set is left alone" "hasn 'tailscale set'"
check "upgrade: dnsmasq inactive -> not restarted" "hasn 'restart dnsmasq'"
check "upgrade: disabled service stays off" "hasn 'enable jumpboxd' && hasn 'restart jumpboxd'"

HAVE_USER=1 IN_GROUP=1 ACTIVE=0 ENABLED=1 run postinst configure 0.1.0
check "upgrade, enabled: restarted, not re-enabled" "has 'systemctl restart jumpboxd' && hasn 'enable jumpboxd'"

printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; case "$1" in daemon-reload|restart) exit 1;; is-*) exit 0;; esac\n' >"$S/systemctl"
HAVE_USER=1 IN_GROUP=1 run postinst configure 0.1.0; rc=$?
check "postinst survives failing dnsmasq/daemon-reload/restart" "[ $rc = 0 ]"
rmdir "$T/sd"
HAVE_USER=1 IN_GROUP=1 run postinst configure; rc=$?
check "no systemd (chroot): exit 0, enable only" "[ $rc = 0 ] && has 'systemctl enable jumpboxd' && hasn daemon-reload && hasn 'restart'"
HAVE_USER=1 IN_GROUP=1 run postinst abort-upgrade 0.1.0
check "postinst: non-configure is a no-op" "[ ! -s '$T/log' ]"

printf '#!/bin/sh\necho "systemctl $*" >>"$LOG"; case "$1" in is-active) [ "$ACTIVE" = 1 ];; stop) exit 1;; esac\n' >"$S/systemctl"
ACTIVE=1 run prerm remove; rc=$?
check "prerm remove: exit 0 even if stop fails" "[ $rc = 0 ]"
check "prerm remove: stop, disable, drop-in removed, dnsmasq restarted" \
    "has 'systemctl stop jumpboxd' && has 'systemctl disable jumpboxd' && has 'rm -f /etc/dnsmasq.d/jumpbox.conf' && has 'systemctl restart dnsmasq'"
check "prerm remove: 2222 listener stopped, units disabled, guard table deleted" \
    "has 'systemctl stop cp0-sftp' && has 'systemctl disable cp0-guard cp0-sftp' && has 'nft delete table inet cp0_guard'"
ACTIVE=1 run prerm upgrade 0.1.1
check "prerm upgrade: stop only (the guard stays loaded)" "has 'systemctl stop jumpboxd' && hasn disable && hasn 'rm ' && hasn dnsmasq && hasn nft"
ACTIVE=0 run prerm deconfigure
check "prerm deconfigure: drop-in removed, dnsmasq inactive -> not restarted, not disabled" \
    "has 'rm -f /etc/dnsmasq.d/jumpbox.conf' && hasn 'restart dnsmasq' && hasn disable"
ACTIVE=1 run prerm failed-upgrade 0.1.1
check "prerm failed-upgrade: no-op" "[ ! -s '$T/log' ]"

run postrm purge; rc=$?
check "postrm purge: config and state removed, user kept"     "[ $rc = 0 ] && [ \"\$(cat '$T/log')\" = 'rm -rf /etc/jumpbox /var/lib/jumpbox /etc/ssh/sshd_config.d/40-cp0-harden.conf.disabled' ]"
for a in remove upgrade abort-install; do
    run postrm $a; rc=$?
    check "postrm $a: no-op" "[ $rc = 0 ] && [ ! -s '$T/log' ]"
done

[ "$fails" = 0 ] && echo "all packaging checks passed" || echo "$fails packaging check(s) failed"
exit "$fails"
