"""No external hosts, model credentials or provider traffic in these tests."""
import base64
import os
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import patch

from security import egress


class ModelEgress(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "xt_model_login"
        self.login = b"f0" * 24
        self.path.write_bytes(self.login)
        env = patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": directory.name,
                                      "XT_OPENAI_EGRESS": "local"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_default_and_unrelated_destinations_keep_original_dialer(self):
        with patch.object(egress, "dial") as direct, patch.object(egress, "_openai_link") as link:
            connect = egress.model_dialer({egress.OPENAI_HOST, "another.invalid"})
            connect("another.invalid")
            direct.assert_called_once_with("another.invalid")
            link.assert_not_called()
            connect(egress.OPENAI_HOST)
            link.assert_called_once_with(self.login)
            del os.environ["XT_OPENAI_EGRESS"]
            os.environ["HTTPS_PROXY"] = "http://example.invalid"
            self.path.unlink()
            self.assertIs(egress.model_dialer(()), direct)

    def test_managed_provider_and_dedicated_credential_are_required(self):
        with self.assertRaises(ValueError):
            egress.model_dialer(())
        self.path.write_bytes(b"malformed\r\n")
        with self.assertRaises(ValueError):
            egress.model_dialer({egress.OPENAI_HOST})
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            egress.model_dialer({egress.OPENAI_HOST})
        os.environ["XT_OPENAI_EGRESS"] = "fallback"
        with self.assertRaises(ValueError):
            egress.model_dialer({egress.OPENAI_HOST})

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "requires Linux peer authentication")
    def test_fragmented_local_handshake_has_one_literal_destination(self):
        with patch.object(socket, "socket") as create:
            conn = create.return_value
            conn.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
            conn.recv.side_effect = [b"HTTP/1.1 200 ", b"Connection established\r\n", b"\r\n"]
            actual = egress.model_dialer({egress.OPENAI_HOST})(egress.OPENAI_HOST)
            self.assertIs(actual, conn)
            create.assert_called_once_with(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.connect.assert_called_once_with("/run/xt-model-link.sock")
            conn.sendall.assert_called_once_with(
                b"CONNECT api.openai.com:443 HTTP/1.1\r\nHost: api.openai.com:443\r\n"
                b"Proxy-Authorization: Basic " + base64.b64encode(b"xt-model:" + self.login)
                + b"\r\n\r\n")
            conn.close.assert_not_called()

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "requires Linux peer authentication")
    def test_rejection_does_not_retry_directly_or_disclose_local_credential(self):
        for uid, reply in [(7, b""), (0, b""), (0, b"HTTP/1.1 407 denied\r\n\r\n"),
                           (0, b"HTTP/1.1 2000 bad\r\n\r\n"), (0, b"A" * 4096),
                           (0, b"HTTP/1.1 200 OK\r\n\r\nextra")]:
            with self.subTest(uid=uid, size=len(reply)), patch.object(socket, "socket") as create, \
                    patch.object(egress, "dial") as direct:
                conn = create.return_value
                conn.getsockopt.return_value = struct.pack("3i", 1, uid, 0)
                conn.recv.return_value = reply
                with self.assertRaises(ConnectionError) as err:
                    egress.model_dialer({egress.OPENAI_HOST})(egress.OPENAI_HOST)
                self.assertNotIn(self.login.decode(), str(err.exception))
                conn.close.assert_called_once()
                if uid != 0:
                    conn.sendall.assert_not_called()
                direct.assert_not_called()
