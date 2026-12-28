"""No public tunnel, real credentials, parking database or hardware required."""
import io
import http.cookiejar
import urllib.request
import threading
import os
from pathlib import Path
import queue
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from flask import Flask
import launch_parking as launcher
import serve_waitress as entry


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.key = "x" * 43
        self.app = Flask(__name__)
        self.app.add_url_rule("/", "index", lambda: "home")
        self.app.add_url_rule("/scan", "scan", lambda: "scan")
        entry.configure_demo_access(self.app, self.key)
        self.client = self.app.test_client()

    def test_no_public_scanner(self):
        for url in ("/", "/scan", "/?invite=wrong", "/api/status", "/admin"):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_invitation_sets_secure_cookie_and_cleans_url(self):
        r = self.client.get("/?invite=" + self.key, base_url="https://localhost")
        self.assertEqual((r.status_code, r.location), (303, "/"))
        for part in ("__Host-parking-demo=", "HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
            self.assertIn(part, r.headers["Set-Cookie"])
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.client.get("/scan", base_url="https://localhost").status_code, 200)
        self.assertEqual(self.app.test_client().get("/scan").status_code, 403)

    def test_previous_cookie_rejected(self):
        self.client.set_cookie("__Host-parking-demo", "old")
        self.assertEqual(self.client.get("/scan").status_code, 403)

    def test_serial_mode_refused_before_runtime(self):
        with patch.dict(os.environ, PARKING_LAUNCH_INVITE=self.key, HOST="127.0.0.1",
                        FLASK_SECRET_KEY="test"), patch.object(entry.parking_system, "USE_SERIAL", True), \
                patch.object(entry.parking_system, "ADMIN_PASSWORD", "test"), \
                patch.dict(entry.parking_system.app.config, SESSION_COOKIE_SECURE=True), \
                patch.object(entry.parking_system, "start_runtime") as start:
            with self.assertRaises(RuntimeError):
                entry.main()
            start.assert_not_called()

    def test_old_manual_start_unchanged(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(entry, "serve") as serve, \
                patch.object(entry.parking_system, "start_runtime", return_value=True), \
                patch.object(entry, "configure_demo_access") as guard:
            entry.main()
            guard.assert_not_called()
            serve.assert_called_once_with(entry.parking_system.app, host="127.0.0.1", port=5000, threads=8)

    def test_local_script_preferred(self):
        with tempfile.TemporaryDirectory() as d, patch.object(launcher, "ROOT", Path(d)), \
                patch.dict(os.environ, {"SystemRoot": d}, clear=True):
            with self.assertRaises(launcher.LaunchError):
                launcher.server_command()
            Path(d, "start.ps1").touch()
            cmd = launcher.server_command()
            self.assertIn("start.ps1 -Tunnel", cmd[-1])
            self.assertNotIn("-ExecutionPolicy", cmd)

    def test_port_validation_and_conflict(self):
        for raw in ("0", "65536", "abc", "-3"):
            with self.assertRaises(launcher.LaunchError):
                launcher.check_port(raw)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            with self.assertRaises(launcher.LaunchError):
                launcher.check_port(str(sock.getsockname()[1]))

    def test_only_exact_cloudflare_hostname_after_registration(self):
        events = queue.Queue()
        launcher.read_tunnel(["https://name.trycloudflare.com.bad\n",
                              "https://example.org\n", "INF | https://one-two.trycloudflare.com/ |\n",
                              "INF Registered tunnel connection connIndex=0\n"], events)
        self.assertEqual(launcher.tunnel_url(events, {}, 1), "https://one-two.trycloudflare.com")
        self.assertTrue(events.empty())

    def test_tunnel_timeout(self):
        with self.assertRaises(launcher.LaunchError):
            launcher.tunnel_url(queue.Queue(), {}, 0)

    def test_server_failure_does_not_start_tunnel(self):
        child = Mock()
        child.poll.return_value = 1
        job = Mock()
        with patch.object(launcher.subprocess, "Popen", return_value=child) as popen, \
                patch.object(launcher, "ready", return_value=False), self.assertRaises(launcher.LaunchError):
            launcher.run(job, ["server"], ["tunnel"], 5000, self.fail, lambda: False)
        popen.assert_called_once()
        job.close.assert_called_once()

    def test_tunnel_exit_detected(self):
        tunnel = Mock()
        tunnel.poll.return_value = 1
        with self.assertRaisesRegex(launcher.LaunchError, "Cloudflare exited"):
            launcher.tunnel_url(queue.Queue(), {"Cloudflare": tunnel}, 1)

    def test_local_waitress_and_stub_tunnel_end_to_end(self):
        # Run actual Waitress in a subprocess without starting application workers.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        script = """
import serve_waitress as entry
p = entry.parking_system
p.USE_SERIAL = False
p.start_runtime = lambda: True
entry.main()
"""
        stub = """
import os,sys,time
assert sys.argv[-1] == 'http://127.0.0.1:%d'
assert not any(os.environ.get(k) for k in ('ADMIN_PASSWORD','BLYNK_TOKEN','FLASK_SECRET_KEY','PARKING_LAUNCH_INVITE'))
print('INF | https://local-test.trycloudflare.com |', flush=True)
print('INF Registered tunnel connection', flush=True)
time.sleep(10)
""" % port
        def open_local(url):
            self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/\?invite=[\w-]{43}$")
            cookies = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPCookieProcessor(cookies))
            with opener.open(url, timeout=5) as page:
                self.assertEqual(page.status, 200)
                self.assertNotIn("invite", page.url)
                login = page.url + "admin/login"
            with opener.open(login, timeout=5) as page:
                self.assertEqual(page.status, 200)
            self.assertTrue({"parking-local-session","parking-local-access"} <= {c.name for c in cookies})
            self.assertFalse(launcher.ready(port, url.split("=")[1], "parking-local-access"))

        browser = Mock(side_effect=open_local)
        probe = threading.Event()
        def check(url):
            probe.set()
            return "ready"
        import time
        until = time.monotonic() + 10
        job = Mock()
        with patch.dict(os.environ, ADMIN_PASSWORD="fake", FLASK_SECRET_KEY="fake", BLYNK_TOKEN="fake"), \
                patch.object(launcher, "phone_status", side_effect=check), redirect_stdout(io.StringIO()) as log:
            launcher.run(job, [sys.executable, "-c", script], [sys.executable, "-c", stub],
                         port, browser, lambda: "[PHONE READY]" in log.getvalue() or time.monotonic() > until)
        browser.assert_called_once()
        self.assertTrue(probe.is_set())
        self.assertIn("https://local-test.trycloudflare.com/?invite=", log.getvalue())
        self.assertEqual(job.add.call_count, 2)
        job.close.assert_called_once()
        for call in job.add.call_args_list:
            self.assertIsNotNone(call.args[0].poll())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell and Job Object smoke test")
    def test_windows_job_and_script_handoff(self):
        # Use a disposable script only. Never run the developer's start.ps1.
        import subprocess
        with tempfile.TemporaryDirectory(prefix="parking test ") as folder, \
                patch.object(launcher, "ROOT", Path(folder)):
            Path(folder, "start.ps1").write_text(
                'param([switch]$Tunnel)\nif (!$Tunnel) { exit 2 }\n'
                'Write-Output "tunnel-ready"\nStart-Sleep -Seconds 10\n', encoding="ascii")
            job = launcher.WindowsJob()
            with subprocess.Popen(launcher.server_command(), cwd=folder, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as proc:
                try:
                    job.add(proc)
                    proc.stdin.write(b"run\r\n")
                    proc.stdin.close()
                    self.assertEqual(proc.stdout.readline().strip(), b"tunnel-ready")
                finally:
                    job.close()
                proc.wait(timeout=5)

    def test_nxdomain_then_recovery(self):
        events = queue.Queue()
        launcher.read_tunnel(["https://new.trycloudflare.com", "Registered tunnel connection"], events)
        done = Mock()
        done.is_set.return_value = done.wait.return_value = False
        with patch.object(launcher.http.client, "HTTPSConnection") as connection, redirect_stdout(io.StringIO()) as log:
            client = connection.return_value
            client.request.side_effect = [socket.gaierror(), None]
            client.getresponse.return_value.status = 403
            client.getresponse.return_value.read.return_value = b"Open the full private link shown in the parking launcher."
            launcher.monitor_phone(events, {}, "test-key", done)
        self.assertIn("DNS lookup failed", log.getvalue())
        self.assertIn("[PHONE READY]", log.getvalue())
        self.assertEqual(client.request.call_count, 2)
        self.assertNotIn("test-key", str(client.request.call_args_list))

    def test_persistent_dns_failure_does_not_announce_ready(self):
        done = Mock()
        done.is_set.return_value = done.wait.return_value = False
        with patch.object(launcher, "tunnel_url", return_value="https://bad.trycloudflare.com"), \
                patch.object(launcher, "phone_status", return_value="DNS lookup failed"), \
                redirect_stdout(io.StringIO()) as log:
            launcher.monitor_phone(None, {}, "test-key", done)
        self.assertIn("Laptop access remains available", log.getvalue())
        self.assertIn("[PHONE UNVERIFIED]", log.getvalue())
        self.assertNotIn("[PHONE READY]", log.getvalue())

    def test_no_redirect_or_unrelated_origin_is_accepted(self):
        with patch.object(launcher.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            self.assertNotEqual(launcher.phone_status("https://new.trycloudflare.com"), "ready")
            response.status = 403
            response.read.return_value = b"unrelated"
            self.assertNotEqual(launcher.phone_status("https://new.trycloudflare.com"), "ready")
            self.assertNotEqual(launcher.phone_status("https://example.org"), "ready")
            self.assertEqual(connection.call_count, 2)

    def test_access_links_are_not_interchangeable(self):
        app = Flask(__name__)
        app.config.update(SECRET_KEY="test", SESSION_COOKIE_SECURE=True)
        entry.configure_demo_access(app, "phone-key", "local-key")
        browser = app.test_client()
        local = {"parking.laptop": True}
        self.assertEqual(browser.get("/?invite=local-key").status_code, 403)
        self.assertEqual(browser.get("/?invite=phone-key", environ_overrides=local).status_code, 403)
        r = browser.get("/?invite=phone-key", base_url="https://localhost")
        self.assertIn("Secure", r.headers["Set-Cookie"])
        self.assertEqual(browser.get("/", environ_overrides=local).status_code, 403)
        r = browser.get("/?invite=local-key", environ_overrides=local)
        self.assertNotIn("Secure", r.headers["Set-Cookie"])
        self.assertIn("HttpOnly", r.headers["Set-Cookie"])

    def test_missing_cloudflare_keeps_laptop_open(self):
        job = Mock()
        browser = Mock()
        app = Mock()
        app.poll.return_value = None
        with patch.object(launcher.subprocess, "Popen", return_value=app) as popen, \
                patch.object(launcher, "ready", return_value=True), redirect_stdout(io.StringIO()) as log:
            launcher.run(job, ["server"], None, 5000, browser, Mock(side_effect=[False, False, True]))
        popen.assert_called_once()
        self.assertTrue(browser.call_args.args[0].startswith("http://127.0.0.1:"))
        self.assertIn("Laptop access remains available", log.getvalue())
        job.close.assert_called_once()
