#!/usr/bin/env bash
# The public documents: README for someone new, licences, version, store credits. Run by ctest (no build needed).
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
R="$HERE/README.md"
C="$HERE/packaging/copyright"
J="$HERE/app-builder.json"
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }

for h in '# JumpBox' '## What you need' '## Install' '## First use' '## Build from source' '## Tests' '## License' \
         '## Reference' '## Versions'; do
    check "README heading: $h" "grep -qxF '$h' '$R'"
done
# the reference sections come after the parts for someone new
check "README: Reference after License" \
    "[ \$(grep -nxF '## License' '$R' | cut -d: -f1) -lt \$(grep -nxF '## Reference' '$R' | cut -d: -f1) ]"
check "README: no links into docs/" "! grep -qE '\]\((\.\./\.\./)?docs/' '$R'"
# a tab or a stray control byte breaks a command a reader copies
check "README: no control characters" "! LC_ALL=C grep -q '[[:cntrl:]]' '$R'"
check "README: installs from ~/debs, never /tmp" "grep -qF 'sudo apt install ~/debs/jumpbox_0.4.0_arm64.deb' '$R' && ! grep -qE '/tmp([^a-z]|$)' '$R'"
check "README: one changelog line for this version" "[ \$(grep -c '^- 0\.4\.0: ' '$R') = 1 ]"

check "version 0.4.0" "grep -qE '^  \"version\": \"0\.4\.0\",\$' '$J'"
check "store: source_repo, author, licence" "python3 -c '
import json, sys
s = json.load(open(sys.argv[1]))[\"store\"]
assert (s[\"source_repo\"], s[\"author\"][\"github\"], s[\"license\"]) == (
    \"https://github.com/elsattchmo/cardputerzero-apps\", \"elsattchmo\", \"PolyForm-Noncommercial-1.0.0\")
' '$J'"

# a sentence from each licence in packaging/copyright, not just its label
check "copyright: DEP-5 header" "grep -qxF 'Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/' '$C'"
check "copyright: the screen app's stanza" "grep -qxF 'Files: usr/share/APPLaunch/bin/jumpbox' '$C' && grep -qxF 'License: PolyForm-Noncommercial-1.0.0 and MIT and Bitstream-Vera' '$C'"
for w in 'Required Notice: Copyright (c) 2026 elsattchmo' \
         'Any noncommercial purpose is a permitted purpose.' \
         'Copyright (c) Project Nayuki. (MIT License)' \
         'Permission is hereby granted, free of charge, to any person obtaining a copy of' \
         'DejaVu changes are in the public domain' \
         'The Font Software may be sold as part of a larger software package but no'; do
    check "copyright: $w" "grep -qF '$w' '$C'"
done
check "build-deb.sh installs the copyright" "grep -qF '\"\$PK/copyright\" \"\$STAGE/usr/share/doc/jumpbox/copyright\"' '$HERE/packaging/build-deb.sh'"
check "build-deb.sh: Maintainer" "grep -qxF 'Maintainer: elsattchmo <noreply@example.invalid>' '$HERE/packaging/build-deb.sh' && ! grep -q '^Maintainer: [^e]' '$HERE/packaging/build-deb.sh'"

[ "$fails" = 0 ] && echo "all document checks passed" || echo "$fails document check(s) failed"
exit "$fails"
