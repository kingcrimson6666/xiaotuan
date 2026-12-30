import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy.security import xiaotuan_identity as identity


class XiaotuanIdentityTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve() / "hermes"
        self.home.mkdir(mode=0o700)
        self.target = self.home / "SOUL.md"

    def write(self, content):
        self.target.write_bytes(content)
        self.target.chmod(0o600)

    def test_new_profile_and_repeat_install(self):
        self.assertEqual(identity.install_identity(self.home), "create")
        self.assertFalse(self.target.exists())
        self.assertEqual(identity.install_identity(self.home, apply=True), "installed")
        intro = self.target.read_text(encoding="utf-8")
        self.assertTrue(intro.startswith("你是小团（Xiaotuan）"))
        self.assertIn("小团基于 Hermes Agent", intro)
        self.assertNotIn("You are Hermes Agent", intro)
        self.assertNotIn("DeepSeek", intro)
        self.assertNotIn("GPT", intro)
        old = self.target.stat()
        self.assertEqual(identity.install_identity(self.home, apply=True), "current")
        self.assertEqual(old, self.target.stat())
        if os.name == "posix":
            self.assertEqual(old.st_mode & 0o777, 0o600)

    def test_only_reviewed_default_is_replaced(self):
        self.write(b"fixture")
        with patch.object(identity, "UPSTREAM_SHA256", hashlib.sha256(b"fixture").hexdigest()):
            self.assertEqual(identity.install_identity(self.home), "replace-default")
            self.assertEqual(self.target.read_bytes(), b"fixture")
            self.assertEqual(identity.install_identity(self.home, apply=True), "installed")
        self.assertEqual(identity.install_identity(self.home), "current")

    def test_custom_content_survives(self):
        self.write(b"You are Hermes Agent, built by Nous Research. Customized.")
        before = self.target.read_bytes()
        with self.assertRaisesRegex(ValueError, "preserved"):
            identity.install_identity(self.home, apply=True)
        self.assertEqual(before, self.target.read_bytes())

    def test_read_timestamp_change_does_not_block_install(self):
        self.write(b"fixture")
        os.utime(self.target, (1, 1))
        with patch.object(identity, "UPSTREAM_SHA256", hashlib.sha256(b"fixture").hexdigest()):
            self.assertEqual(identity.install_identity(self.home, apply=True), "installed")

    def test_concurrent_customization_survives(self):
        self.write(b"fixture")
        sync = os.fsync

        def customize(fd):
            sync(fd)
            self.write(b"operator changed this")

        with patch.object(identity, "UPSTREAM_SHA256", hashlib.sha256(b"fixture").hexdigest()), \
             patch.object(identity.os, "fsync", side_effect=customize), \
             self.assertRaisesRegex(ValueError, "changed during installation"):
            identity.install_identity(self.home, apply=True)
        self.assertEqual(self.target.read_bytes(), b"operator changed this")
        self.assertEqual(list(self.home.iterdir()), [self.target])

    def test_writer_failure_preserves_profile(self):
        self.write(b"fixture")
        with patch.object(identity, "UPSTREAM_SHA256", hashlib.sha256(b"fixture").hexdigest()), \
             patch.object(identity.os, "replace", side_effect=OSError("test")), \
             self.assertRaises(OSError):
            identity.install_identity(self.home, apply=True)
        self.assertEqual(self.target.read_bytes(), b"fixture")
        self.assertEqual(list(self.home.iterdir()), [self.target])

    def test_unrelated_home_is_not_touched(self):
        other = self.home.parent / ".hermes"
        other.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            identity.install_identity(other, apply=True)
        self.assertEqual(list(other.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "requires POSIX filesystem permissions")
    def test_unsafe_targets_are_not_touched(self):
        other = self.home.parent / "outside"
        other.write_bytes(b"outside")
        self.target.symlink_to(other)
        with self.assertRaises(ValueError):
            identity.install_identity(self.home, apply=True)
        self.target.unlink()
        os.link(other, self.target)
        with self.assertRaises(ValueError):
            identity.install_identity(self.home, apply=True)
        self.target.unlink()
        self.home.chmod(0o755)
        with self.assertRaises(ValueError):
            identity.install_identity(self.home, apply=True)
        self.assertEqual(other.read_bytes(), b"outside")
