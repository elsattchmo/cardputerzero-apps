#!/bin/bash
# cyd-launcher must not outlive cpzs-slot: run with `make test` (builds tests/test_launcher on fake_plat.c).
T=/tmp/cyd-launcher-test # matches the Makefile's -D paths
L="$PWD/tests/test_launcher"
fails=0
rm -rf "$T" && mkdir -p "$T/apps" "$T/extra" "$T/base/bin"
printf '[Desktop Entry]\nName=Rel\nExec=bin/rel\nType=Application\n' > "$T/apps/rel.desktop"
printf '#!/bin/sh\nexec sleep 301\n' > "$T/base/bin/rel"; chmod +x "$T/base/bin/rel"
printf '[Desktop Entry]\nName=Sleeper\nExec=sleep 300\nType=Application\n' > "$T/apps/sleeper.desktop"
# an app of the extra dir (ours): listed when its program exists, not when it doesn't
printf '[Desktop Entry]\nName=Xtra\nExec=bin/xtra\nType=Application\n' > "$T/extra/xtra.desktop"
printf '#!/bin/sh\nexec sleep 302\n' > "$T/base/bin/xtra"; chmod +x "$T/base/bin/xtra"
printf '[Desktop Entry]\nName=Nobin\nExec=bin/nobin\nType=Application\n' > "$T/extra/nobin.desktop"
export CYD_LAUNCHER_SOCK="$T/launcher.sock"

check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }
# gone within 3 s
gone() { for _ in $(seq 30); do kill -0 "$1" 2>/dev/null || return 0; sleep 0.1; done; return 1; }
fresh_touch() { rm -f "$T/touch"; mkfifo "$T/touch"; }

# the touchscreen (a uinput device of cpzs-slot's) goes away: POLLHUP, no spinning
fresh_touch
"$L" 2>/dev/null & p=$!
exec 3>"$T/touch"; sleep 0.3; exec 3>&-
check "touch hangup ends the launcher" "gone $p"
kill -9 $p 2>/dev/null; wait $p 2>/dev/null

# the keyboard clone goes away: plat_poll_key's 1 with KEY_NONE_ ends the loop
fresh_touch
FAKE_KBD_GONE=1 "$L" 2>/dev/null & p=$!
check "keyboard gone ends the launcher" "gone $p"
kill -9 $p 2>/dev/null; wait $p 2>/dev/null

# the parent (cpzs-slot) is killed, with an app open: the launcher closes the app and exits
fresh_touch
bash -c "\"$L\" 2>/dev/null & echo \$! > $T/pid; exec sleep 300" & parent=$!
for _ in $(seq 30); do [ -S "$CYD_LAUNCHER_SOCK" ] && break; sleep 0.1; done
p=$(cat "$T/pid")
python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"open sleeper\n"); print(s.recv(200).decode().strip())' "$CYD_LAUNCHER_SOCK"
app=$(pgrep -P "$p" -x sleep)
check "the app started" "[ -n '$app' ]"
kill -9 $parent; wait $parent 2>/dev/null
check "parent death ends the launcher" "gone $p"
check "parent death closes the app" "[ -n '$app' ] && gone $app"
kill -9 $p $app 2>/dev/null

# a relative Exec (bin/rel) runs from the stock launcher's directory
fresh_touch
"$L" 2>/dev/null & p=$!
for _ in $(seq 30); do [ -S "$CYD_LAUNCHER_SOCK" ] && break; sleep 0.1; done
python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"open rel\n"); print(s.recv(200).decode().strip())' "$CYD_LAUNCHER_SOCK"
sleep 0.3
check "a relative Exec starts from the base directory" "pgrep -x -f 'sleep 301' >/dev/null"
pkill -f 'sleep 301'; kill -9 $p 2>/dev/null; wait $p 2>/dev/null

# an app of the extra directory opens; one whose program is missing is unknown
fresh_touch
"$L" 2>/dev/null & p=$!
for _ in $(seq 30); do [ -S "$CYD_LAUNCHER_SOCK" ] && break; sleep 0.1; done
ask() { python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.argv[2].encode()+b"\n"); print(s.recv(200).decode().strip())' "$CYD_LAUNCHER_SOCK" "$1"; }
check "an app of the extra dir with no program is unknown" "ask 'open nobin' | grep -q unknown"
ask 'open xtra' >/dev/null
sleep 0.3
check "an app of the extra dir starts" "pgrep -x -f 'sleep 302' >/dev/null"
pkill -f 'sleep 302'; kill -9 $p 2>/dev/null; wait $p 2>/dev/null

# an app's detached helper (setsid, double fork) ends with the app: on close, and when the app exits by itself
for mode in close self; do
    rm -f "$T/helper"
    [ $mode = close ] && tail='exec sleep 300' || tail='sleep 1'
    printf '#!/bin/sh\n(setsid sh -c "echo \\$\\$ > %s/helper; exec sleep 600" </dev/null >/dev/null 2>&1 &)\n%s\n' "$T" "$tail" > "$T/det.sh"
    chmod +x "$T/det.sh"
    printf '[Desktop Entry]\nName=Det\nExec=%s/det.sh\nType=Application\n' "$T" > "$T/apps/det.desktop"
    fresh_touch
    "$L" 2>/dev/null & p=$!
    for _ in $(seq 30); do [ -S "$CYD_LAUNCHER_SOCK" ] && break; sleep 0.1; done
    python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"open det\n"); s.recv(200)' "$CYD_LAUNCHER_SOCK"
    sleep 0.5
    h=$(cat "$T/helper" 2>/dev/null)
    check "$mode: the detached helper started" "[ -n '$h' ] && kill -0 '$h'"
    [ $mode = close ] && python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"close\n"); s.recv(200)' "$CYD_LAUNCHER_SOCK"
    for _ in $(seq 40); do kill -0 "$h" 2>/dev/null || break; sleep 0.1; done
    check "$mode: the detached helper is ended" "! kill -0 '$h' 2>/dev/null"
    check "$mode: no zombie children left" "! ps --ppid $p -o stat= | grep -q Z"
    kill -9 $p $h 2>/dev/null; wait $p 2>/dev/null
done

# two helpers that ignore SIGTERM: close still returns inside ~4 s (one shared grace) and both are gone
rm -f "$T/h1" "$T/h2"
cat > "$T/det.sh" <<EOS
#!/bin/sh
for n in 1 2; do (setsid sh -c "trap '' TERM; echo \\$\\$ > $T/h\$n; while :; do sleep 1; done" </dev/null >/dev/null 2>&1 &); done
exec sleep 300
EOS
chmod +x "$T/det.sh"
fresh_touch
"$L" 2>/dev/null & p=$!
for _ in $(seq 30); do [ -S "$CYD_LAUNCHER_SOCK" ] && break; sleep 0.1; done
python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"open det\n"); s.recv(200)' "$CYD_LAUNCHER_SOCK"
sleep 0.7
h1=$(cat "$T/h1" 2>/dev/null); h2=$(cat "$T/h2" 2>/dev/null)
t0=$(date +%s%N)
python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"close\n"); s.recv(200)' "$CYD_LAUNCHER_SOCK"
dt=$((($(date +%s%N) - t0) / 1000000))
check "stubborn helpers: close took under 4 s (${dt} ms)" "[ -n '$h1' ] && [ -n '$h2' ] && [ $dt -lt 4000 ]"
check "stubborn helpers: both gone" "! kill -0 '$h1' 2>/dev/null && ! kill -0 '$h2' 2>/dev/null"
kill -9 $p $h1 $h2 2>/dev/null; wait $p 2>/dev/null

rm -rf "$T"
[ $fails = 0 ] && echo "all PASS" || echo "$fails FAILED"
exit $((fails != 0))
