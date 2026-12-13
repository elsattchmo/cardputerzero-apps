"""The public face of the package: README for someone new, licences, version and store credits."""
import json
import os
import re
import unittest

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def read(*p):
    with open(os.path.join(APP, *p), encoding="utf-8", newline="") as f:
        return f.read()


class PublicDocs(unittest.TestCase):
    def test_version(self):
        from jbweb import __version__
        self.assertEqual(__version__, "0.16.0")
        self.assertEqual(json.loads(read("app-builder.json"))["version"], __version__)

    def test_store_credits(self):
        a = json.loads(read("app-builder.json"))
        self.assertEqual(a["package_name"], "jbweb")
        s = a["store"]
        self.assertEqual((s["source_repo"], s["author"]["github"], s["author"]["display_name"], s["license"]),
                         ("https://github.com/elsattchmo/cardputerzero-apps", "elsattchmo", "elsattchmo",
                          "PolyForm-Noncommercial-1.0.0"))
        for k in ("summary", "description", "categories", "permissions"):
            self.assertTrue(s[k], k)

    def test_maintainer(self):
        d = read("packaging", "build-deb.sh")
        self.assertEqual(d.count("Maintainer: elsattchmo <noreply@example.invalid>"), 2)   # jbweb and jbweb-private
        self.assertNotIn("Cardputer-Zero-Fun", d)

    def test_readme_for_someone_new(self):
        r = read("README.md")
        heads = ["## What you need", "## Install", "## First use", "## Build from source", "## Tests", "## License",
                 "## Reference"]
        at = [r.find("\n" + h + "\n") for h in heads]
        self.assertNotIn(-1, at, [h for h, i in zip(heads, at) if i < 0])
        self.assertEqual(at, sorted(at))   # in this order, the reference last
        self.assertNotIn("](../../docs", r)
        self.assertNotRegex(r, r"\]\(docs/")
        self.assertNotIn("/tmp/", r)   # debs are staged in ~/debs
        self.assertIn("~/debs", r)
        self.assertIn("jbweb_0.16.0_all.deb", r)

    def test_readme_jumpbox_deb_is_the_depends_floor(self):
        floor = re.search(r"jumpbox \(>= ([\d.]+)\)", read("packaging", "build-deb.sh")).group(1)
        self.assertIn("sudo apt install ~/debs/jumpbox_%s_arm64.deb" % floor, read("README.md"))

    def test_readme_has_no_control_characters(self):
        # a "\1" or "\t" mangled into a control byte breaks a command a reader copies
        bad = sorted({hex(ord(c)) for c in read("README.md") if ord(c) < 0x20 and c != "\n"})
        self.assertEqual(bad, [])

    def test_readme_names_nothing_private(self):
        # the export's never-exported strings, where the list exists (it is not in the public tree)
        ps = os.path.join(APP, "..", "..", "tools", "export", "private-strings.txt")
        if not os.path.exists(ps):
            self.skipTest("no tools/export/private-strings.txt here")
        with open(ps, encoding="utf-8") as f:
            words = [w.strip().lower() for w in f if w.strip() and not w.startswith("#")]
        low = read("README.md").lower()
        self.assertEqual([n for n, w in enumerate(words, 1) if w in low], [])   # by number, never the string

    def test_copyright(self):
        c = read("packaging", "copyright")
        self.assertTrue(c.startswith("Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"))
        for s in ("License: PolyForm-Noncommercial-1.0.0\n Required Notice: Copyright (c) 2026 elsattchmo",
                  "# PolyForm Noncommercial License 1.0.0",
                  "Files: usr/lib/jbweb/static/vendor/qrcodegen.js",
                  "Copyright (c) Project Nayuki. (MIT License)",
                  "Files: usr/lib/jbweb/static/vendor/xterm/*",
                  "xterm.js 5.3.0",
                  "Copyright (c) 2017-2019, The xterm.js authors"):
            self.assertIn(s, c)
        # xterm.js's LICENSE, verbatim (DEP-5 continuation lines: a space in front, "." for an empty line)
        lic = read("static", "vendor", "xterm", "LICENSE")
        self.assertIn("\n".join(" " + (l or ".") for l in lic.rstrip("\n").split("\n")), c)
        # qrcodegen's permission text as its header has it
        self.assertIn(" Permission is hereby granted, free of charge, to any person obtaining a copy of\n"
                      " this software and associated documentation files", c)
        self.assertIn("Permission is hereby granted, free of charge, to any person obtaining a copy of\n"
                      " * this software and associated documentation files", read("static", "vendor", "qrcodegen.js"))
        # every License: a Files stanza names has its text
        used = set(re.findall(r"^License: (\S+)$", c.split("\n\nLicense:", 1)[0], re.M))
        for name in used:
            self.assertRegex(c, r"\n\nLicense: %s\n " % re.escape(name))
        d = read("packaging", "build-deb.sh")
        self.assertIn('install -m 0644 "$PK/copyright" "$STAGE/usr/share/doc/jbweb/copyright"', d)
        self.assertIn('install -m 0644 "$PK/copyright" "$PDOC/copyright"', d)


if __name__ == "__main__":
    unittest.main()
