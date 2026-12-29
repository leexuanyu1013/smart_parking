"""Isolated HTTP bridge, dashboard and SQLite transaction tests."""
import hmac
import os
import unittest
from unittest.mock import patch
import parking_system as p
import wifi_bridge as w
from test_concurrency import IsolatedParking

EMPTY = "P:0,0,0,0,0,0,4,0,0"
ENTER = "P:1,0,0,0,0,0,4,0,0"
PARK = "P:0,0,1,0,0,0,3,0,0"
EXIT = "P:0,1,0,0,0,0,4,0,0"
KEY = "3a" * 32


class Bridge(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(p, "USE_WIFI", True))
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        p.USE_SERIAL = True
        p.state.update(last_sensor_at=None, hw_synced=False, prev_ir1=None, prev_ir2=None)
        self.dev = w.device_app(p, KEY).test_client()
        self.web = p.app.test_client()
        with self.web.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=p._admin_session_now(), _csrf_token="test")

    def signing(self, packet):
        nonce = self.dev.get("/esp").text
        client = "ab"*16
        tag = hmac.digest(KEY.encode(), f"request:{nonce}:{client}:{packet}".encode(), "sha256")
        return {"X-Nonce": nonce, "X-Client": client, "X-Signature": tag.hex()}

    def post(self, packet, code=200):
        headers = self.signing(packet)
        r = self.dev.post("/esp", data=packet, headers=headers)
        self.assertEqual(r.status_code, code, r.data)
        if code == 200:
            data = f"reply:{headers['X-Nonce']}:{headers['X-Client']}:{r.text}"
            self.assertEqual(r.headers["X-Signature"], hmac.digest(KEY.encode(), data.encode(), "sha256").hex())
        return r.text

    def action(self, path, **data):
        return self.web.post(path, data=dict(data, csrf_token="test"),
                             headers={"X-Requested-With": "XMLHttpRequest"})

    def scan(self, gate):
        r = self.action("/scan/"+gate, vehicle_id="CAR001")
        self.assertEqual(r.status_code, 200, r.data)

    def entry(self):
        self.post(EMPTY)
        self.post(ENTER)
        self.scan("entry")

    def parked(self):
        self.entry()
        sid = p.state["pending_entry"]["session_id"]
        self.assertEqual(self.post(ENTER), "C:IN_OK")
        self.assertEqual(self.post("P:1,0,0,0,0,0,4,1,0"), "")
        for _ in range(3):
            self.post(PARK)
        self.assertEqual(self.row(sid)["bay_number"], 1)
        self.assertEqual(self.row(sid)["session_status"], "ACTIVE")
        self.post(EXIT)
        self.scan("exit")
        return sid

    def admitted(self):
        self.entry()
        self.post(ENTER)
        self.post("P:1,0,0,0,0,0,4,1,0")
        return p.state["pending_entry"]["session_id"]

    def repeat(self, packet):
        for _ in range(3):
            self.post(packet)

    def test_automatic_after_noise(self):
        sid = self.admitted()
        self.post(PARK)
        self.assertEqual(self.action("/assign_pending_bay", session_id=sid, bay=1).status_code, 409)
        self.assertIsNone(self.row(sid)["bay_number"])
        self.assertFalse(p.build_admin_state_snapshot()["pending_entry"]["recovery"])
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 2)

    def test_ambiguous_recovery(self):
        sid = self.admitted()
        self.repeat("P:0,0,0,1,1,0,2,0,0")
        self.assertIsNone(self.row(sid)["bay_number"])
        self.assertTrue(p.build_admin_state_snapshot()["pending_entry"]["recovery"])
        self.assertEqual(self.action("/assign_pending_bay", session_id=sid, bay=4).status_code, 409)
        self.assertEqual(self.action("/assign_pending_bay", session_id=sid, bay=2).status_code, 200)
        self.assertEqual(self.row(sid)["bay_number"], 2)

    def test_timeout_requires_review(self):
        sid = self.admitted()
        p.state["pending_entry"]["created_ts"] -= 61
        self.repeat(PARK)
        self.assertIsNone(self.row(sid)["bay_number"])
        self.assertTrue(p.build_admin_state_snapshot()["pending_entry"]["recovery"])

    def test_move_expired(self):
        sid = self.admitted()
        self.repeat(PARK)
        self.post(EMPTY)
        p.state["bay_move"]["until"] -= 21
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 1)

    def test_conflicting_session_blocks_move(self):
        sid = self.admitted()
        self.repeat(PARK)
        self.insert_session(vehicle="CAR002", bay=2)
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 1)

    def test_move_keeps_session(self):
        sid = self.admitted()
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.post(EMPTY)
        self.post(PARK)
        self.assertEqual(self.row(sid)["bay_number"], 2)
        self.repeat(PARK)
        self.assertEqual(self.row(sid)["bay_number"], 1)
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")

    def test_no_move_across_disconnect(self):
        sid = self.admitted()
        self.repeat(PARK)
        self.post(EMPTY)
        p.state["last_sensor_at"] -= 6
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 1)

    def test_no_move_with_two_destinations(self):
        sid = self.admitted()
        self.repeat(PARK)
        self.repeat("P:0,0,0,1,1,0,2,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 1)

    def test_no_move_during_exit_detection(self):
        sid = self.admitted()
        self.repeat(PARK)
        self.post(EXIT)
        self.repeat("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(self.row(sid)["bay_number"], 1)

    def test_paid_checkout_through_clearance(self):
        sid = self.parked()
        self.assertEqual(self.post(EXIT), "")
        self.assertEqual(self.action("/confirm_pay", session_id=sid).status_code, 200)
        self.assertEqual(self.post(EXIT), "PAY:OK")
        self.assertEqual(self.post("P:0,1,0,0,0,0,4,0,1"), "")
        self.assertEqual(self.row(sid)["session_status"], "EXIT_AUTHORIZED")
        self.post(EMPTY)
        self.assertEqual(self.row(sid)["session_status"], "COMPLETED")

    def test_free_checkout_needs_gate_feedback(self):
        self.action("/admin/billing-mode", billing_mode="real")
        sid = self.parked()
        self.assertEqual(self.post(EXIT), "PAY:OK")
        self.post(EMPTY)
        self.assertEqual(self.row(sid)["session_status"], "EXIT_AUTHORIZED")
        self.assertEqual(self.post(EXIT), "")

    def test_invalid_packet_no_approval(self):
        self.entry()
        last = p.state["last_sensor_at"]
        for bad in ("P:bad", "P:1,0,0,0,0,0,3,0,0", ENTER+"\nPAY:OK", ENTER+",1", "S:1,0,0,0,0,0"):
            self.assertNotIn("IN_OK", self.post(bad, 400))
        self.assertEqual(p.state["last_sensor_at"], last)
        self.assertEqual(self.post(EMPTY), "")
        self.assertEqual(self.post(ENTER), "")

    def test_bad_signature(self):
        self.assertEqual(self.dev.post("/esp", data=ENTER, headers=self.signing(EMPTY)).status_code, 403)
        self.assertIsNone(p.state["last_sensor_at"])

    def test_replay(self):
        headers = self.signing(ENTER)
        for status in (200, 409):
            self.assertEqual(self.dev.post("/esp", data=ENTER, headers=headers).status_code, status)

    def test_expired_challenge(self):
        with patch.object(w.time, "monotonic", return_value=1):
            headers = self.signing(EMPTY)
        self.assertEqual(self.dev.post("/esp", data=EMPTY, headers=headers).status_code, 409)

    def test_ir1_held_park_before_close_and_rearm(self):
        sid = self.admitted()
        self.repeat("P:1,0,0,1,0,0,3,1,0")
        self.assertEqual(self.row(sid)["bay_number"], 2)
        self.assertEqual(p.state["gate_in"], 1)
        self.assertEqual(p.state["ir1"], 1)
        self.assertTrue(p.build_admin_state_snapshot()["ir1_hold"])
        self.assertEqual(p.build_admin_state_snapshot()["parked"]["bay"], 2)
        self.post("P:1,0,0,1,0,0,3,0,0")
        self.assertEqual(self.action("/scan/entry", vehicle_id="CAR002").status_code, 409)
        self.post("P:0,0,0,1,0,0,3,0,0")
        self.post("P:1,0,0,1,0,0,3,0,0")
        self.assertEqual(self.action("/scan/entry", vehicle_id="CAR002").status_code, 200)

    def test_delayed_feedback_uses_stable_candidate_without_resend(self):
        self.entry()
        pe = p.state["pending_entry"]
        self.assertEqual(self.post(ENTER), "C:IN_OK")
        pe["wifi_until"] -= 5
        for _ in range(3):
            self.assertEqual(self.post("P:1,0,0,1,0,0,3,0,0"), "")
        self.assertIsNone(self.row(pe["session_id"])["bay_number"])
        self.assertEqual(pe["candidate"], 2)
        self.assertEqual(p.build_admin_state_snapshot()["pending_entry"]["motion"], "VERIFYING BAY")
        self.assertEqual(self.post("P:1,0,0,1,0,0,3,1,0"), "")
        self.assertEqual(self.row(pe["session_id"])["bay_number"], 2)

    def test_late_after_deadline_requires_recovery(self):
        self.entry()
        self.post(ENTER)
        pe = p.state["pending_entry"]
        pe["feedback_until"] -= 11
        self.repeat("P:1,0,0,1,0,0,3,1,0")
        self.assertEqual(pe["candidate"], 2)
        self.assertFalse(pe["gate_cmd_accepted"])
        self.assertIsNone(self.row(pe["session_id"])["bay_number"])
        self.assertEqual(p.build_admin_state_snapshot()["pending_entry"]["motion"], "VERIFY ENTRY")
        self.assertEqual(self.action("/assign_pending_bay", session_id=pe["session_id"], bay=2).status_code, 200)

    def test_feedback_after_ir1_clear(self):
        self.entry()
        self.post(ENTER)
        self.assertEqual(self.post(EMPTY), "")
        self.repeat("P:0,0,0,1,0,0,3,1,0")
        self.assertIsNone(p.state["pending_entry"])
        self.assertEqual(p.get_sessions()[0]["bay_number"], 2)

    def test_uncommanded_gate_cannot_assign(self):
        self.entry()
        self.repeat("P:1,0,0,1,0,0,3,1,0")
        self.assertFalse(p.state["pending_entry"]["gate_cmd_accepted"])
        self.assertIsNone(p.get_sessions()[0]["bay_number"])

    def test_new_ir_cycle_invalidates_pending_feedback(self):
        self.entry()
        self.post(ENTER)
        self.post(EMPTY)
        self.repeat("P:1,0,0,1,0,0,3,1,0")
        self.assertTrue(p.state["pending_entry"]["ambiguous"])
        self.assertIsNone(p.get_sessions()[0]["bay_number"])

    def test_link_loss_disarms_late_feedback(self):
        self.entry()
        self.post(ENTER)
        p.state["last_sensor_at"] -= 6
        self.repeat("P:1,0,0,1,0,0,3,1,0")
        self.assertFalse(p.state["pending_entry"]["gate_cmd_accepted"])
        self.assertIsNone(p.get_sessions()[0]["bay_number"])

    def test_candidate_clears_before_open(self):
        self.entry()
        self.post(ENTER)
        self.repeat("P:1,0,0,1,0,0,3,0,0")
        self.assertEqual(p.state["pending_entry"]["candidate"], 2)
        self.post("P:1,0,0,0,0,0,4,1,0")
        self.assertIsNone(p.state["pending_entry"]["candidate"])
        self.assertIsNone(p.get_sessions()[0]["bay_number"])

    def lcd_post(self, packet):
        h = self.signing(packet)
        response = self.dev.post("/esp", data=packet, headers=h)
        self.assertEqual(response.status_code, 200)
        lcd = response.headers["X-LCD"]
        signed = f"lcd:{h['X-Nonce']}:{h['X-Client']}:{lcd}"
        self.assertEqual(response.headers["X-LCD-Signature"],
                         hmac.digest(KEY.encode(), signed.encode(), "sha256").hex())
        self.assertRegex(lcd, r"^L:([IWZPTE]|F[0-9]{8})$")
        return lcd, response.text

    def test_lcd_fee_and_signed_gate_separation(self):
        self.assertEqual(self.lcd_post(EMPTY), ("L:I", ""))
        sid = self.parked()
        frame, reply = self.lcd_post(EXIT)
        self.assertEqual(frame, "L:F%08d" % round(self.row(sid)["parking_fee"]*100))
        self.assertEqual(reply, "")
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.assertEqual(self.lcd_post(EXIT), ("L:P", "PAY:OK"))
        self.post("P:0,1,0,0,0,0,4,0,1")
        self.assertEqual(self.lcd_post(EMPTY), ("L:P", ""))
        p.state["lcd_departure"] = (p.time.monotonic()-1, "L:P")
        self.assertEqual(self.lcd_post(EMPTY), ("L:T", ""))
        p.state["lcd_departure"] = (p.time.monotonic()-6, "L:P")
        self.assertEqual(self.lcd_post(EMPTY), ("L:I", ""))

    def test_lcd_free_never_says_paid(self):
        self.action("/admin/billing-mode", billing_mode="real")
        self.parked()
        self.assertEqual(self.lcd_post(EXIT), ("L:Z", "PAY:OK"))
        self.post("P:0,1,0,0,0,0,4,0,1")
        self.assertEqual(self.lcd_post(EMPTY)[0], "L:Z")

    def test_lcd_withdraws_fee_when_car_leaves(self):
        self.parked()
        self.assertEqual(self.lcd_post(EMPTY)[0], "L:W")
        self.assertEqual(self.lcd_post(EXIT)[0], "L:W")

    def test_lcd_farewell_interrupted_by_new_arrival(self):
        p.state["lcd_departure"] = (p.time.monotonic(), "L:P")
        self.assertEqual(self.lcd_post(EXIT), ("L:W", ""))
        self.assertEqual(self.lcd_post(EMPTY), ("L:I", ""))

    def test_retry_limit(self):
        self.entry()
        self.assertEqual([self.post(ENTER) for _ in range(4)], ["C:IN_OK"]*3 + [""])

    def test_expired_approval(self):
        self.entry()
        p.state["pending_entry"]["wifi_until"] -= 6
        self.assertEqual(self.post(ENTER), "")

    def test_stale_recovery(self):
        self.entry()
        p.state["last_sensor_at"] -= 6
        self.assertEqual(p.serial_status(), "Stale")
        p.state["last_sensor_at"] -= 10
        self.assertEqual(p.serial_status(), "Disconnected")
        self.assertEqual(self.post(ENTER), "")
        self.assertEqual(p.serial_status(), "Synced")
        self.assertFalse(p.state["entry_scan_requested"])

    def test_payment_after_presence_loss(self):
        sid = self.parked()
        self.post(EMPTY)
        self.post(EXIT)
        self.assertFalse(p.complete_payment(expected_session_id=sid))
        self.scan("exit")
        self.assertTrue(p.complete_payment(expected_session_id=sid))

    def test_listener_separation(self):
        self.assertEqual(self.web.get("/esp").status_code, 404)
        for path in ("/", "/api/status", "/admin", "/scan"):
            self.assertEqual(self.dev.get(path).status_code, 404)
        self.assertEqual(self.dev.post("/esp", data=b"P"*129).status_code, 413)

    def test_phone_requires_admin(self):
        self.post(EMPTY)
        self.post(ENTER)
        with self.web.session_transaction() as s:
            s["is_admin"] = False
        self.assertEqual(self.web.get("/scan").status_code, 302)
        self.assertEqual(self.action("/scan/entry", vehicle_id="CAR001").status_code, 403)
        self.assertEqual(self.post(ENTER), "")

    def test_selector(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import control_panel as ui
        app = ui.QApplication.instance() or ui.QApplication([])
        dialog = ui.ModeDialog()
        with patch.object(w, "local_ips", return_value=["172.20.10.2"]):
            dialog.mode.setCurrentIndex(2)
            self.assertFalse(dialog.go.isEnabled())
            dialog.device_key.setText(KEY)
            self.assertTrue(dialog.go.isEnabled())
            self.assertEqual(dialog.selection(), ("wifi", "172.20.10.2", KEY))
            dialog.ip.setEditText("0.0.0.0")
            self.assertFalse(dialog.go.isEnabled())
            dialog.mode.setCurrentIndex(0)
            self.assertIsNone(dialog.selection())
        dialog.close()

    def test_admin_camera_link(self):
        response = self.web.get("/admin")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/scan"', response.data)
        self.assertEqual(self.web.get("/scan").status_code, 200)
        self.assertEqual(self.action("/sim_entry").status_code, 403)

    def test_out_of_order_and_expired_admin(self):
        old = self.signing(ENTER)
        self.post(EMPTY)
        self.assertEqual(self.dev.post("/esp", data=ENTER, headers=old).status_code, 409)
        self.post(ENTER)
        with self.web.session_transaction() as session:
            session["admin_authenticated_at"] = 0
        self.assertEqual(self.action("/scan/entry", vehicle_id="CAR001").status_code, 403)
        self.assertEqual(self.post(ENTER), "")

    def test_closed_gate_resend(self):
        sid = self.parked()
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.post(EMPTY)
        self.assertFalse(p.resend_exit_command(sid))
        self.post(EXIT)
        self.assertEqual(self.post(EXIT), "")
        self.assertTrue(p.resend_exit_command(sid))
        self.assertEqual(self.post(EXIT), "PAY:OK")

    def test_verify_freshness_on_reconnect(self):
        self.entry()
        p.state["last_sensor_at"] -= 20
        self.assertEqual(self.action("/scan/entry", vehicle_id="CAR001").status_code, 503)
        self.post(EMPTY)
        self.assertEqual(self.post(ENTER), "")
