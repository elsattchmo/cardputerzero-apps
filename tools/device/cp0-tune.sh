#!/bin/sh
# cp0-tune: free RAM, CPU and battery on the CardputerZero; everything it changes can be put back.
#
#   sudo sh cp0-tune.sh status          what is on/off now (sudo optional)
#   sudo sh cp0-tune.sh apply           save the current state, then tune (reboot afterwards)
#   sudo sh cp0-tune.sh revert          put back exactly what apply saved (reboot afterwards)
#   sh cp0-tune.sh apply --dry-run      print what apply would do, change nothing
#
# What apply does (each line is undone by revert):
#   - gpu_mem 128 -> 64 in /boot/firmware/config.txt   (+64 MB for Linux; camera uses CMA, which stays)
#   - HDMI off: video=HDMI-A-1:d on the kernel line     (battery; no HDMI monitor until revert)
#   - boot to multi-user, not the HDMI desktop (lightdm and the desktop session's panel/portals/gvfs)
#   - stop + disable: Bluetooth audio, Bluetooth, NFS leftovers, udisks2, accounts-daemon,
#     RaspyJack, Caddy, gpsd (system); zeroclaw (pi's user session)
#   - journald capped at 16 MB
#   - keeps pi lingering, so APPLaunch (the Cardputer screen) and jbweb's helpers still start at boot
set -eu

STATE=/var/lib/cp0-tune
CONFIG=/boot/firmware/config.txt
CMDLINE=/boot/firmware/cmdline.txt
JDROP=/etc/systemd/journald.conf.d/cp0-tune.conf
GPU_MEM=64
HDMI_OFF="video=HDMI-A-1:d"
SYS_UNITS="lightdm.service bluealsa-aplay.service bluealsa.service bluetooth.service rpcbind.socket rpcbind.service
nfs-blkmap.service udisks2.service accounts-daemon.service raspyjack-webui.service raspyjack-device.service
caddy.service gpsd.socket gpsd.service"
USER_NAME=pi
USER_UNITS="zeroclaw.service"

DRY=0
for a in "$@"; do [ "$a" = "--dry-run" ] && DRY=1; done

run() { if [ "$DRY" = 1 ]; then echo "would: $*"; else "$@"; fi; }
need_root() { [ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }; }
uctl() {   # systemctl for pi's user manager (it runs: pi lingers)
    uid=$(id -u "$USER_NAME")
    run env XDG_RUNTIME_DIR="/run/user/$uid" runuser -u "$USER_NAME" -- systemctl --user "$@"
}
unit_state() { printf '%s %s' "$(systemctl is-enabled "$1" 2>/dev/null || true)" "$(systemctl is-active "$1" 2>/dev/null || true)"; }
uunit_state() {
    uid=$(id -u "$USER_NAME")
    e=$(XDG_RUNTIME_DIR="/run/user/$uid" runuser -u "$USER_NAME" -- systemctl --user is-enabled "$1" 2>/dev/null || true)
    s=$(XDG_RUNTIME_DIR="/run/user/$uid" runuser -u "$USER_NAME" -- systemctl --user is-active "$1" 2>/dev/null || true)
    printf '%s %s' "$e" "$s"
}

status() {
    echo "applied:   $([ -d "$STATE" ] && echo "yes ($(cat "$STATE/applied-at" 2>/dev/null))" || echo no)"
    echo "gpu_mem:   $(sed -n 's/^gpu_mem=//p' "$CONFIG" | head -1)  (vcgencmd: $(vcgencmd get_mem gpu 2>/dev/null || echo ?))"
    echo "HDMI:      $(grep -q "$HDMI_OFF" "$CMDLINE" && echo off || echo on)"
    echo "boot to:   $(systemctl get-default)"
    echo "journald:  $([ -f "$JDROP" ] && echo "capped 16M" || echo default), using $(journalctl --disk-usage 2>/dev/null | grep -o '[0-9.]*[KMG]' | head -1)"
    echo "linger pi: $(loginctl show-user "$USER_NAME" -p Linger --value 2>/dev/null || echo ?)"
    for u in $SYS_UNITS; do printf '  %-26s %s\n' "$u" "$(unit_state "$u")"; done
    if [ "$(id -u)" = 0 ]; then for u in $USER_UNITS; do printf '  %-26s %s (user %s)\n' "$u" "$(uunit_state "$u")" "$USER_NAME"; done; fi
    free -m | sed -n '1,2p'
}

apply() {
    need_root
    [ ! -d "$STATE" ] || { echo "already applied ($(cat "$STATE/applied-at")): revert first" >&2; exit 1; }
    # 1. save everything revert needs, before changing anything
    run mkdir -p "$STATE"
    if [ "$DRY" = 0 ]; then
        cp -p "$CONFIG" "$STATE/config.txt"
        cp -p "$CMDLINE" "$STATE/cmdline.txt"
        systemctl get-default > "$STATE/default-target"
        loginctl show-user "$USER_NAME" -p Linger --value > "$STATE/linger" 2>/dev/null || echo no > "$STATE/linger"
        : > "$STATE/units"
        for u in $SYS_UNITS; do echo "sys $u $(unit_state "$u")" >> "$STATE/units"; done
        for u in $USER_UNITS; do echo "user $u $(uunit_state "$u")" >> "$STATE/units"; done
    fi
    # 2. boot config (takes effect at the next boot)
    if grep -q '^gpu_mem=' "$CONFIG"; then run sed -i "s/^gpu_mem=.*/gpu_mem=$GPU_MEM/" "$CONFIG"
    else run sh -c "echo gpu_mem=$GPU_MEM >> $CONFIG"; fi
    grep -q "$HDMI_OFF" "$CMDLINE" || run sed -i "1 s/\$/ $HDMI_OFF/" "$CMDLINE"
    # 3. keep pi's user session (APPLaunch, jbweb-audio, jbweb-shell) starting without the desktop login
    run loginctl enable-linger "$USER_NAME"
    run systemctl set-default multi-user.target
    # 4. services
    for u in $SYS_UNITS; do
        [ "$(systemctl is-enabled "$u" 2>/dev/null || true)" = "not-found" ] && continue
        run systemctl disable --now "$u" || true
    done
    for u in $USER_UNITS; do uctl disable --now "$u" || true; done
    # 5. journald
    run mkdir -p "$(dirname "$JDROP")"
    if [ "$DRY" = 0 ]; then printf '[Journal]\nSystemMaxUse=16M\n' > "$JDROP"; else echo "would: write $JDROP"; fi
    run systemctl restart systemd-journald
    run journalctl --vacuum-size=16M
    [ "$DRY" = 1 ] || date -Is > "$STATE/applied-at"
    echo "applied. Reboot for gpu_mem and HDMI: sudo reboot"
}

revert() {
    need_root
    [ -d "$STATE" ] || { echo "nothing to revert (not applied)" >&2; exit 1; }
    run cp -p "$STATE/config.txt" "$CONFIG"
    run cp -p "$STATE/cmdline.txt" "$CMDLINE"
    run systemctl set-default "$(cat "$STATE/default-target")"
    [ "$(cat "$STATE/linger")" = yes ] || run loginctl disable-linger "$USER_NAME"
    while read -r kind u enabled active; do
        if [ "$kind" = sys ]; then
            case "$enabled" in enabled) run systemctl enable "$u" || true ;; esac
            [ "$active" = active ] && { run systemctl start "$u" || true; }
        else
            case "$enabled" in enabled) uctl enable "$u" || true ;; esac
            [ "$active" = active ] && { uctl start "$u" || true; }
        fi
    done < "$STATE/units"
    run rm -f "$JDROP"
    run systemctl restart systemd-journald
    [ "$DRY" = 1 ] || mv "$STATE" "$STATE.reverted-$(date +%Y%m%d%H%M%S)"
    echo "reverted. Reboot for gpu_mem and HDMI: sudo reboot"
}

case "${1:-status}" in
    status) status ;;
    apply) apply ;;
    revert) revert ;;
    *) sed -n '2,8p' "$0"; exit 2 ;;
esac
