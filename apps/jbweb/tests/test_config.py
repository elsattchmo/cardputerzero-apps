import os
import tempfile
import unittest

from jbweb.config import check_password, hash_password, write_password


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "etc", "password")

    def tearDown(self):
        self.d.cleanup()

    def test_roundtrip(self):
        h = hash_password("correct horse")
        self.assertTrue(check_password("correct horse", h))
        self.assertFalse(check_password("wrong", h))
        self.assertNotEqual(h, hash_password("correct horse"))  # salted

    def test_malformed(self):
        for bad in ("", "x", "a$b", "scrypt$zz$00", "scrypt$00$zz", "a$b$c$d"):
            self.assertFalse(check_password("pw", bad), bad)

    def test_too_long(self):
        hash_password("x" * 128)
        with self.assertRaises(ValueError):
            hash_password("x" * 129)

    def test_write_replaces_symlink(self):
        os.makedirs(os.path.dirname(self.path))
        victim = os.path.join(self.d.name, "victim")
        open(victim, "w").write("keep")
        os.symlink(victim, self.path)
        write_password(self.path, "hash1")
        self.assertEqual(open(victim).read(), "keep")
        self.assertFalse(os.path.islink(self.path))
        self.assertEqual(open(self.path).read().strip(), "hash1")

    def test_write_fixes_mode_and_leaves_no_temp(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").write("old")
        os.chmod(self.path, 0o644)
        write_password(self.path, "new")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["password"])


if __name__ == "__main__":
    unittest.main()
