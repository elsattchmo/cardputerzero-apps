#!/usr/bin/env bash
# make-sums.sh <dir> [--addons]: write <dir>/SHA256SUMS for the .deb files in <dir> (not its subdirs), one
# "<sha256 hex>  <file>" line each (sha256sum's format), sorted by name. A release carries it as an asset next to its
# debs; jbweb's app updates install only a deb whose line matches.
#
# A deb name must be [a-z0-9._-] only (as <pkg>_<version>_<arch>.deb). Without --addons any name containing
# "private" is refused, so the public sums never list an add-on; with --addons every deb must be an add-on
# (<pkg>-private_<version>_<arch>.deb), so the two kinds never mix. Any refusal leaves <dir> as it was.
set -euo pipefail
export LC_ALL=C

usage() { echo "usage: make-sums.sh <dir> [--addons]" >&2; exit 2; }
die() { echo "make-sums: $*" >&2; exit 1; }

DIR= ADDONS=
for a in "$@"; do
    case $a in
        --addons) ADDONS=1 ;;
        -*) usage ;;
        *) [ -z "$DIR" ] || usage; DIR=$a ;;
    esac
done
[ -n "$DIR" ] || usage
[ -d "$DIR" ] || { echo "make-sums: $DIR is not a directory" >&2; exit 2; }
cd -- "$DIR"

shopt -s nullglob
debs=()
while IFS= read -r f; do debs+=("$f"); done < <(for f in *.deb; do printf '%s\n' "$f"; done | sort)
[ "${#debs[@]}" -gt 0 ] || die "no .deb files in $DIR"

for f in "${debs[@]}"; do
    [ -f "$f" ] || die "$f: not a regular file"
    [[ $f =~ ^[a-z0-9._-]+$ ]] || die "$f: name not [a-z0-9._-] only"
    if [ -n "$ADDONS" ]; then
        [[ $f == *-private_*_*.deb ]] || die "$f: not an add-on (<pkg>-private_<version>_<arch>.deb); with --addons, add-ons only"
    else
        [[ $f != *private* ]] || die "$f: an add-on (its name has 'private'): publish it from the add-ons repo, with --addons"
    fi
done

tmp=$(mktemp .SHA256SUMS.XXXXXX)
trap 'rm -f -- "$tmp"' EXIT
sha256sum -- "${debs[@]}" > "$tmp"
chmod 644 "$tmp"
mv -f -- "$tmp" SHA256SUMS
trap - EXIT
echo "make-sums: wrote $DIR/SHA256SUMS (${#debs[@]} debs)"
