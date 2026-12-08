#!/bin/sh
# Run all jbweb tests from anywhere; non-zero exit on failure.
# Packaging checks run too when root with dpkg-deb (they build the .deb); otherwise they are skipped.
cd "$(dirname "$0")/.." || exit 1
python3 -m unittest discover -s tests -t . "$@" || exit 1
if [ "$(id -u)" = 0 ] && command -v dpkg-deb >/dev/null 2>&1; then
    bash tests/test_packaging.sh
else
    echo "skip tests/test_packaging.sh (needs root and dpkg-deb)"
fi
