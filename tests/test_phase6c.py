"""Phase 6C offline regression checks."""
import os
import io
import json
import queue
import threading
import unittest
from unittest.mock import Mock, patch
import launch_parking as lp

ORIGIN = "http://127.0.0.1:5000"
URL = "https://sample-test.ngrok-free.app"


class TunnelTests(unittest.TestCase):
    def discover(self, **modify):
        item = dict(name="parking-test", upstream={"url": ORIGIN}, url=URL)
        item.update(modify)
        with patch.object(lp.http.client, "HTTPConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"endpoints": [item]}).encode()
            return lp.ngrok_url("parking-test", ORIGIN)

    def test_free_domains(self):
        for suffix in ("app", "dev"):
            url = URL[:-3] + suffix
            self.assertEqual(self.discover(url=url), url)

    def test_reject_unrelated_endpoint(self):
        self.assertIsNone(self.discover(name="another"))
        self.assertIsNone(self.discover(upstream={"url": ORIGIN+"1"}))
        for url in (URL+".invalid", URL+"/path", URL.replace("https:", "http:")):
            self.assertIsNone(self.discover(url=url))

    def test_probe_has_no_invitation(self):
        with patch.object(lp.http.client, "HTTPSConnection") as client:
            conn = client.return_value
            conn.getresponse.return_value.status = 403
            conn.getresponse.return_value.read.return_value = b"full private link"
            conn.getresponse.return_value.getheader.return_value = "correct"
            self.assertEqual(lp.phone_status(URL, "correct"), "ready")
            self.assertEqual(conn.request.call_args.args, ("GET", "/api/status"))
            self.assertIn("ngrok-skip-browser-warning", conn.request.call_args.kwargs["headers"])

    def simulate(self, mode):
        app = Mock()
        app.poll.return_value = None
        agent = Mock(stdout=None)
        agent.poll.return_value = 1 if mode == "exit" else None
        cf = Mock(stdout=io.StringIO("https://example.trycloudflare.com\nRegistered tunnel connection\n"))
        cf.poll.return_value = None
        requests = queue.Queue()
        log = []
        def receive(kind, msg, link):
            log.append((kind, msg, link))
            if mode == "switch" and kind == "ready" and link.startswith(URL):
                requests.put("Cloudflare")
        def stop():
            if len(log) > 20:
                self.fail("unexpected retry")
            return any(k == "ready" and (mode != "switch" or "trycloudflare" in link)
                       for k, _, link in log)
        def spawn(cmd, **kwargs):
            self.assertNotIn("ADMIN_PASSWORD", kwargs["env"])
            self.assertNotIn("PARKING_LAUNCH_INVITE", kwargs["env"])
            self.assertNotIn("NGROK_AUTHTOKEN", kwargs["env"])
            if cmd[0] == "ngrok":
                self.assertIn("--inspect=false", cmd)
                if mode == "error":
                    raise OSError("bad executable")
                return agent
            return cf
        with patch.dict(os.environ, ADMIN_PASSWORD="dummy", NGROK_AUTHTOKEN="dummy"), \
                patch.object(lp.subprocess, "Popen", side_effect=spawn), \
                patch.object(lp, "ngrok_url", return_value=URL), \
                patch.object(lp, "phone_status", return_value="ready"):
            lp.supervise_phone(Mock(), app, ["cloudflare"], None if mode=="missing" else ["ngrok"],
                               5000, "demo", stop, receive, requests, {})
        app.kill.assert_not_called()
        if mode == "ok":
            agent.kill.assert_called_once()
            cf.kill.assert_not_called()
            self.assertEqual(log[-1][-1], URL+"/?invite=demo")
        else:
            cf.kill.assert_called_once()
            self.assertEqual(log[-1][-1], "https://example.trycloudflare.com/?invite=demo")
        if mode == "switch":
            agent.kill.assert_called_once()

    def test_primary(self):
        self.simulate("ok")

    def test_manual_switch(self):
        self.simulate("switch")

    def test_missing(self):
        self.simulate("missing")

    def test_early_exit(self):
        self.simulate("exit")

    def test_spawn_failure(self):
        self.simulate("error")

    def test_timeout(self):
        app = Mock()
        app.poll.return_value = None
        agent = Mock(stdout=None)
        agent.poll.return_value = None
        states = []
        with patch.object(lp.subprocess, "Popen", return_value=agent), \
                patch.object(lp, "check_ngrok"), patch.object(lp, "time") as clock:
            clock.monotonic.side_effect = [0, 46]
            lp.supervise_phone(Mock(), app, ["cf"], ["ngrok"], 5000, "key",
                               lambda: "Cloudflare" in states,
                               lambda k, m, u: states.append(m), queue.Queue(), {})
        self.assertIn("Cloudflare", states)
        self.assertTrue(any("timed out" in msg for msg in states))

    def test_missing_upstream_url_still_discovers_candidate(self):
        for shape in (None, {}, "", {"url": None}, ORIGIN):
            self.assertEqual(self.discover(upstream=shape), URL)

    def test_verify_actual_waitress_origin_without_invite(self):
        from flask import Flask
        from serve_waitress import configure_demo_access
        app = Flask(__name__)
        configure_demo_access(app, "secret-test")
        res = app.test_client().get("/api/status")
        self.assertEqual(res.status_code, 403)
        marker = lp.hmac.digest(b"secret-test", b"parking-origin-v1", "sha256").hex()
        self.assertEqual(res.headers["X-Parking-Launch"], marker)
        with patch.object(lp.http.client, "HTTPSConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = 403
            response.read.return_value = res.data
            response.getheader.side_effect = res.headers.get
            self.assertEqual(lp.phone_status(URL, marker), "ready")
            self.assertNotEqual(lp.phone_status(URL, "different"), "ready")
            self.assertNotEqual(lp.phone_status(URL), "ready")
        self.assertEqual(app.test_client().get("/?invite=" + marker).status_code, 403)

    def test_diagnostics_discard_private_logs(self):
        codes = []
        lp.drain_ngrok(["token private", "ERR_NGROK_108 private-url"], codes)
        self.assertEqual(codes, ["ERR_NGROK_108"])


class AgentLaunchTests(unittest.TestCase):
    def test_supervision_precedes_start(self):
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "started"
            def attach(helper):
                self.assertIsNone(helper.poll())
                self.assertFalse(marker.exists())
            job = Mock()
            job.add.side_effect = attach
            cmd = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch(); print('ok')", str(marker)]
            with lp.launch_agent(job, cmd, os.environ.copy(), {}) as helper:
                self.assertEqual(helper.wait(timeout=10), 0)
                self.assertEqual(helper.stdout.read().strip(), "ok")
            job.add.assert_called_once_with(helper)
            self.assertTrue(marker.exists())

    def test_access_denied_never_starts_unsupervised_agent(self):
        import sys
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "must-not-start"
            cmd = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)]
            job = Mock()
            job.add.side_effect = PermissionError(5, "denied")
            with self.assertRaises(PermissionError):
                lp.launch_agent(job, cmd, os.environ.copy(), {})
            self.assertFalse(marker.exists())
            self.assertIsNotNone(job.add.call_args.args[0].poll())

    @unittest.skipUnless(os.name == "nt", "Windows agent job cleanup")
    def test_windows_agent_job_shutdown(self):
        import sys
        job = lp.WindowsJob()
        try:
            cmd = [sys.executable, "-c", "import time; print('started',flush=True); time.sleep(15)"]
            helper = lp.launch_agent(job, cmd, os.environ.copy(), {"creationflags": lp.subprocess.CREATE_NO_WINDOW})
            self.assertEqual(helper.stdout.readline().strip(), "started")
        finally:
            job.close()
        helper.wait(timeout=5)
        helper.stdout.close()

    def test_eof_stops_long_running_agent(self):
        import sys
        cmd = [sys.executable, "-c", "import time; print('ready',flush=True); time.sleep(20)"]
        job = Mock()
        helper = lp.launch_agent(job, cmd, os.environ.copy(), {})
        try:
            self.assertEqual(helper.stdout.readline().strip(), "ready")
            lp.close_tunnel(helper, job, None)
            job.close.assert_called_once()
            self.assertIsNotNone(helper.returncode)
            self.assertTrue(helper.stdout.closed)
        finally:
            if helper.poll() is None:
                helper.kill()
                helper.wait(timeout=3)

    def test_slow_output_reader_does_not_block_shutdown(self):
        proxy, reader, job = Mock(), Mock(), Mock()
        reader.is_alive.return_value = True
        proxy.wait.side_effect = [lp.subprocess.TimeoutExpired("helper", 2), 0]
        proxy.poll.return_value = None
        lp.close_tunnel(proxy, job, reader)
        proxy.stdin.close.assert_called_once()
        job.close.assert_called_once()
        proxy.kill.assert_called_once()
        reader.join.assert_called_once_with(timeout=0.25)
        proxy.stdout.close.assert_not_called()
