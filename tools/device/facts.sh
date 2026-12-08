#!/bin/sh
# Prints the device facts our apps depend on. Runs on the CardputerZero;
# `cz.ps1 facts` pipes it over ssh. Keep it POSIX sh and ASCII.
c() { printf '\n$ %s\n' "$*"; "$@" 2>&1 || echo "(exit $?)"; }
c uname -m
c grep -E '^(PRETTY_NAME|VERSION_CODENAME)=' /etc/os-release
c hostname
c nmcli -t -f RUNNING general
c nmcli -t device
c systemctl is-active NetworkManager avahi-daemon lldpd
c systemctl --user is-active APPLaunch
c sudo -n true
c ip -br addr
c ip route
c ls /usr/share/APPLaunch/bin
