#!/usr/bin/env bash
# Tests for make-sums.sh: bash tools/release/test_make_sums.sh (needs python3 for the expected hashes).
set -euo pipefail
SUMS=$(cd "$(dirname "$0")" && pwd)/make-sums.sh
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fails=0 n=0

ok() { n=$((n + 1)); echo "ok $n - $1"; }
bad() { n=$((n + 1)); fails=$((fails + 1)); echo "FAIL $n - $1"; }
check() { local what=$1; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }
# fresh <name>: an empty test dir (spaces in the path on purpose)
fresh() { D="$T/$1 dir"; rm -rf "$D"; mkdir -p "$D"; }
put() { printf '%s' "$2" > "$D/$1"; }
sha() { python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
# run ...: make-sums.sh with the args; RC, OUT (stdout and stderr)
run() { set +e; OUT=$("$SUMS" "$@" 2>&1); RC=$?; set -e; }
refused() { [ "$RC" -ne 0 ] && [ ! -e "$D/SHA256SUMS" ] && grep -q -- "$1" <<< "$OUT"; }

# two debs, out of order, beside other files: sorted lines in sha256sum's format, nothing else listed
fresh basic
put jumpbox_0.4.0_arm64.deb "jb"
put cydscreen_0.20.1_arm64.deb "cyd"
put notes.txt "x"
put SHA256SUMS "old"
mkdir "$D/sub"; printf 'z' > "$D/sub/lanprobe_1.0_arm64.deb"
run "$D"
check "two debs: exit 0" [ "$RC" -eq 0 ]
want=$(printf '%s  %s\n%s  %s\n' "$(sha "$D/cydscreen_0.20.1_arm64.deb")" cydscreen_0.20.1_arm64.deb \
    "$(sha "$D/jumpbox_0.4.0_arm64.deb")" jumpbox_0.4.0_arm64.deb)
check "two debs: sorted, sha256sum format, old file replaced" [ "$(cat "$D/SHA256SUMS")" = "$want" ]
check "two debs: ends with a newline" [ "$(tail -c 1 "$D/SHA256SUMS" | od -An -c | tr -d ' ')" = '\n' ]
check "two debs: sha256sum -c accepts it" bash -c 'cd "$1" && sha256sum --quiet -c SHA256SUMS' _ "$D"
check "two debs: says what it wrote" grep -q "2 debs" <<< "$OUT"
check "two debs: no temp file left" [ "$(ls -A "$D" | wc -l)" -eq 5 ]

# an empty dir, a dir with no deb, a deb that is a directory
fresh empty
run "$D"
check "empty dir refused" refused "no .deb"
fresh nodeb
put readme.txt "x"
run "$D"
check "no deb refused" refused "no .deb"
fresh dirdeb
mkdir "$D/jbweb_0.10.0_all.deb"
run "$D"
check "a directory named .deb refused" refused "not a regular file"

# private debs never in public sums
fresh priv
put jbweb_0.10.0_all.deb "a"
put jbweb-private_0.10.0_all.deb "b"
run "$D"
check "a -private deb refused without --addons" refused "jbweb-private_0.10.0_all.deb"
fresh priv2
put privatestuff_1.0_all.deb "a"
run "$D"
check "any name with private refused without --addons" refused "privatestuff_1.0_all.deb"
fresh priv3
put jbweb_0.10.0_all.deb "a"
put jbweb-private_0.10.0_all.deb "b"
put SHA256SUMS "old"
run "$D"
check "a refusal leaves an old SHA256SUMS as it was" test "$RC" -ne 0 -a "$(cat "$D/SHA256SUMS")" = old

# --addons: add-on debs only, either argument order
fresh addons
put jbweb-private_0.10.0_all.deb "b"
put jumpbox-private_0.4.0_arm64.deb "c"
run --addons "$D"
check "--addons: two add-ons accepted" [ "$RC" -eq 0 ]
check "--addons: listed sorted" [ "$(cut -d' ' -f3 "$D/SHA256SUMS" | tr '\n' ' ')" = \
    "jbweb-private_0.10.0_all.deb jumpbox-private_0.4.0_arm64.deb " ]
rm -f "$D/SHA256SUMS"
run "$D" --addons
check "--addons after the dir works too" test "$RC" -eq 0 -a -f "$D/SHA256SUMS"
fresh mixed
put jbweb-private_0.10.0_all.deb "b"
put jbweb_0.10.0_all.deb "a"
run --addons "$D"
check "--addons: a base deb refused (the two kinds never mix)" refused "jbweb_0.10.0_all.deb"

# names outside [a-z0-9._-]
for name in "Jbweb_0.10.0_all.deb" "jbweb_0.10.0+1_all.deb" "jb web_0.1_all.deb" "jbweb_0.10.0~rc1_all.deb"; do
    fresh name
    put "$name" "a"
    run "$D"
    check "name '$name' refused" refused "not \[a-z0-9._-\]"
done

# usage
fresh usage
put jbweb_0.10.0_all.deb "a"
run
check "no argument: usage, exit 2" [ "$RC" -eq 2 ]
run "$D" "$D"
check "two dirs: exit 2" [ "$RC" -eq 2 ]
run --private "$D"
check "unknown option: exit 2" [ "$RC" -eq 2 ]
run "$T/missing"
check "missing dir: exit 2" test "$RC" -eq 2
check "missing dir: says so" grep -q "not a directory" <<< "$OUT"
check "usage leaves no file" [ ! -e "$D/SHA256SUMS" ]

echo "$((n - fails))/$n passed"
[ "$fails" -eq 0 ]
