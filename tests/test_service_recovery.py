"""Regression tests for the Windows workbench service."""
from contextlib import closing
from http.client import HTTPConnection
import json
import socket
import unittest
from unittest.mock import patch, Mock

from gamepad.daemon import Daemon, Hub
from gamepad.ui import serve


class ServiceRecoveryTests(unittest.TestCase):
    def test_accept_loop_survives_thread_error_without_console(self):
        server = serve(Hub(), 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.object(server, "process_request", side_effect=RuntimeError("thread")), \
                patch("gamepad.ui._log_exception") as logged:
            with socket.create_connection(server.server_address, timeout=2) as sock:
                self.assertEqual(sock.recv(1), b"")
            logged.assert_called_once()
        with closing(HTTPConnection(*server.server_address, timeout=2)) as conn:
            for endpoint in ("/api/health", "/api/state") * 5:
                conn.request("GET", endpoint)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("build_id", json.loads(response.read()))

    def test_bad_scan_keeps_background_monitor_alive(self):
        d = Daemon(Hub())
        stop = Mock()
        stop.is_set.side_effect = lambda: stop.wait.call_count >= 2
        d.manager.scan = Mock(side_effect=[OSError("unplug"), []])
        with patch("gamepad.daemon.list_hid_pads", return_value=[]), \
                patch("gamepad.daemon.RESCAN_INTERVAL", 0), \
                patch("gamepad.daemon.game_status", return_value={}), \
                patch("gamepad.daemon._log_runtime_error") as logged, \
                patch("gamepad.daemon.other_petitpad_count", return_value=0) as counter:
            d._background_monitor(stop)
        self.assertEqual(d.manager.scan.call_count, 2)
        logged.assert_called_once()
        counter.assert_called_once()
