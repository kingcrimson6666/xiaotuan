import os
import socket
import tempfile
from pathlib import Path
import threading
import unittest

from security.ipc import AuthorityClient, dispatch, create_server


class MockAuthority:
    def paused(self, account):
        return account == "a"

    def approval(self, account, approval_id, *, read_only=False):
        return {"id": approval_id, "read_only": read_only}

    def run_once(self):
        raise AssertionError("Worker access is not exposed through IPC")


class AuthorityBoundary(unittest.TestCase):
    def test_recovery_binding_disables_mutations_until_operator_activation(self):
        def call(method, *args):
            return dispatch(MockAuthority(), {"method": method, "args": list(args), "kwargs": {}},
                            restore_binding="checked-manifest")

        self.assertEqual(call("restore_binding"), {"value": "checked-manifest"})
        for method in ("propose", "decide", "controls"):
            self.assertEqual(call(method)["status"], 409)
        self.assertEqual(call("paused", "a"), {"value": True})
        self.assertEqual(call("approval", "a", "prior"), {"value": {"id": "prior", "read_only": True}})

    def test_method_allowlist_blocks_worker_and_nested_private_members(self):
        for method in ("run_once", "__class__", "store.execute"):
            self.assertEqual(dispatch(MockAuthority(), {"method": method, "args": [], "kwargs": {}})["status"], 404)
        self.assertEqual(dispatch(MockAuthority(), {"method": "paused", "args": ["a"], "kwargs": {}}), {"value": True})

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux kernel peer identity required")
    def test_transient_worker_saturation_keeps_the_request_queued(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "authority.sock"
            with create_server(path, os.getuid(), MockAuthority()) as server:
                for _ in range(20):
                    server.requests_limit.acquire()
                accepted = threading.Event()
                original = server.process_request

                def process(connection, address):
                    accepted.set()
                    original(connection, address)

                server.process_request = process
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                result = []

                def query():
                    try:
                        result.append(AuthorityClient(path).paused("a"))
                    except OSError:
                        result.append(False)

                caller = threading.Thread(target=query, daemon=True)
                caller.start()
                try:
                    self.assertTrue(accepted.wait(1))
                    caller.join(0.06)
                    self.assertTrue(caller.is_alive())
                    server.requests_limit.release()
                    caller.join(2)
                    self.assertEqual(result, [True])
                finally:
                    server.shutdown()
                    thread.join(2)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux kernel peer identity required")
    def test_only_a_kernel_authenticated_peer_can_get_an_authority_result(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "authority.sock"
            for uid, expected in ((os.getuid(), True), (os.getuid() + 1, False)):
                with self.subTest(authorized=expected):
                    with create_server(path, uid, MockAuthority()) as server:
                        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                        thread.start()
                        try:
                            client = AuthorityClient(path)
                            if expected:
                                self.assertTrue(client.paused("a"))
                            else:
                                with self.assertRaises(OSError):
                                    client.paused("a")
                        finally:
                            server.shutdown()
                            thread.join(2)
                    path.unlink()
