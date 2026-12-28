"""Offscreen GUI checks. No real links, system clipboard, tunnel or hardware."""
import os
import queue
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    import control_panel as ui
except ModuleNotFoundError as error:
    if error.name not in {"PySide6", "qrcode"}:
        raise
    ui = None

LOCAL = "http://127.0.0.1:53210/?invite=local-example"
PHONE = "https://example-test.trycloudflare.com/?invite=" + "a" * 43


@unittest.skipIf(ui is None, "Install requirements-panel.txt for panel tests")
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = ui.QApplication.instance() or ui.QApplication([])

    def setUp(self):
        def fake(stop, send):
            while not stop():
                threading.Event().wait(0.01)

        self.panel = ui.Panel(fake)
        self.addCleanup(self.finish)
        self.panel.ensurePolished()
        self.app.processEvents()

    def finish(self):
        self.panel.close()
        self.panel.worker.join(2)
        self.panel.poll()
        self.assertFalse(self.panel.worker.is_alive())
        self.panel.deleteLater()

    def send(self, kind, link=""):
        self.panel.events.put((kind, "Test", link))
        self.panel.poll()

    def test_early_qr_stays_hidden_by_choice(self):
        self.send("verifying", PHONE)
        self.assertIn("UNVERIFIED", self.panel.cloudflare[0].text())
        self.assertFalse(self.panel.code.pixmap().isNull())
        self.assertTrue(self.panel.copy_btn.isEnabled())
        self.panel.toggle_btn.click()
        self.send("verifying", PHONE)
        self.send("ready", PHONE)
        self.assertTrue(self.panel.code.pixmap().isNull())

    def test_disabled_until_ready(self):
        self.assertFalse(self.panel.open_btn.isEnabled())
        self.assertFalse(self.panel.copy_btn.isEnabled())
        self.assertTrue(self.panel.code.pixmap().isNull())

    def test_open_uses_only_laptop_invite(self):
        self.send("laptop", LOCAL)
        self.send("ready", PHONE)
        with patch.object(os, "startfile", create=True) as opened:
            self.panel.open_btn.click()
            opened.assert_called_once_with(LOCAL)

    def test_copy_uses_only_phone_invite(self):
        self.send("laptop", LOCAL)
        self.send("ready", PHONE)
        with patch.object(ui, "QApplication") as app:
            self.panel.copy_btn.click()
            app.clipboard.return_value.setText.assert_called_once_with(PHONE)

    def test_qr_changes_with_invitation(self):
        self.send("ready", PHONE)
        a = self.panel.code.pixmap().toImage()
        self.assertFalse(a.isNull())
        self.send("ready", PHONE[:-1] + "b")
        self.assertNotEqual(a, self.panel.code.pixmap().toImage())

    def test_hide_survives_health_check(self):
        self.send("ready", PHONE)
        self.panel.toggle_btn.click()
        self.send("ready", PHONE)
        self.assertTrue(self.panel.code.pixmap().isNull())
        self.panel.toggle_btn.click()
        self.assertFalse(self.panel.code.pixmap().isNull())

    def test_dns_outage_and_recovery(self):
        self.send("laptop", LOCAL)
        self.send("checking")
        self.assertFalse(self.panel.copy_btn.isEnabled())
        self.send("unverified", PHONE)
        self.assertIn("UNVERIFIED", self.panel.cloudflare[0].text())
        self.assertTrue(self.panel.copy_btn.isEnabled())
        self.send("ready", PHONE)
        self.assertIn("READY", self.panel.cloudflare[0].text())
        self.assertTrue(self.panel.open_btn.isEnabled())

    def test_disconnect_discards_stale_invites(self):
        self.send("laptop", LOCAL)
        self.send("ready", PHONE)
        self.send("disconnected")
        self.send("ready", PHONE)
        self.assertTrue(self.panel.code.pixmap().isNull())
        self.assertFalse(self.panel.copy_btn.isEnabled())
        self.assertTrue(self.panel.open_btn.isEnabled())

    def test_stop_requests_cleanup(self):
        self.panel.stop_btn.click()
        self.assertTrue(self.panel.stop_event.is_set())

    def test_stop_clears_links_even_with_queued_ready_event(self):
        self.send("laptop", LOCAL)
        self.send("ready", PHONE)
        self.panel.close()
        self.send("ready", PHONE)
        self.assertFalse(self.panel.phone or self.panel.local)
        self.assertFalse(self.panel.open_btn.isEnabled())
        self.assertFalse(self.panel.copy_btn.isEnabled())
        self.assertFalse(self.panel.switch_btn.isEnabled())
        self.assertIn("STOPPING", self.panel.cloudflare[0].text())
        self.panel.worker.join(2)
        self.panel.poll()
        self.assertTrue(self.panel.ended)

    def test_worker_error_disables_controls(self):
        self.send("laptop", LOCAL)
        self.send("ready", PHONE)
        self.send("error")
        self.assertFalse(self.panel.open_btn.isEnabled())
        self.assertFalse(self.panel.copy_btn.isEnabled())


class PhoneMonitorTests(unittest.TestCase):
    def test_dns_retry_keeps_qr_and_recovers(self):
        import launch_parking as launcher
        from unittest.mock import Mock
        done = Mock()
        done.is_set.return_value = False
        done.wait.side_effect = [False, False, True]
        events = queue.Queue()
        launcher.read_tunnel(["https://example-test.trycloudflare.com",
                              "Registered tunnel connection"], events)
        log = []
        with patch.object(launcher, "phone_status", side_effect=["ready", "DNS lookup failed", "ready"]):
            launcher.monitor_phone(events, {}, "a"*43, done, lambda k, msg, url: log.append((k, url)))
        self.assertEqual(log, [("verifying", PHONE), ("ready", PHONE),
                               ("verifying", PHONE), ("ready", PHONE)])

    def test_qr_published_before_first_probe(self):
        import launch_parking as launcher
        from unittest.mock import Mock
        done = Mock()
        done.is_set.return_value = False
        done.wait.return_value = True
        log = []
        def probe(url):
            self.assertEqual(log, [("verifying", PHONE)])
            return "Unexpected HTTP response (200)"
        with patch.object(launcher, "tunnel_url", return_value=PHONE.split("/?")[0]), patch.object(launcher, "phone_status", probe):
            launcher.monitor_phone(None, {}, "a"*43, done, lambda k, msg, url: log.append((k, url)))
        self.assertEqual(log[-1], ("checking", ""))
