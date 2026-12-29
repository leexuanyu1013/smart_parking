"""Admin recovery via Flask with isolated SQLite and simulated hardware."""
import time
import unittest
from unittest.mock import patch
import parking_system as p
from test_concurrency import IsolatedParking


class AdminRecovery(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.enterContext(patch.object(p, "USE_WIFI", False))
        self.client = p.app.test_client()
        with self.client.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=p._admin_session_now(), _csrf_token="test")
        self.headers = {"X-CSRF-Token": "test"}

    def details(self, sid):
        return self.client.get(f"/api/admin/sessions/{sid}").get_json()

    def act(self, sid, action="cancel", **kwargs):
        fields = dict(version=self.details(sid)["version"], action=action, confirm="1", reason="Sensor error")
        fields.update(kwargs)
        return self.client.post(f"/api/admin/sessions/{sid}", data=fields, headers=self.headers)

    def hardware(self):
        p.USE_SERIAL = p.USE_WIFI = True
        p.state.update(hw_synced=True, last_sensor_at=time.monotonic(), ir2=0)

    def test_auth_csrf_confirmation_and_reason(self):
        sid = self.insert_session()
        url = f"/api/admin/sessions/{sid}"
        guest = p.app.test_client()
        self.assertEqual(guest.get(url).status_code, 401)
        with guest.session_transaction() as s:
            s["_csrf_token"] = "test"
        self.assertEqual(guest.post(url, headers=self.headers).status_code, 401)
        self.assertEqual(self.client.post(url).status_code, 400)
        self.assertEqual(self.act(sid, confirm="0").status_code, 400)
        self.assertEqual(self.act(sid, reason="").status_code, 409)
        self.assertEqual(self.act(sid, reason="bad").status_code, 409)
        self.assertEqual(self.details(sid)["history"], [])

    def test_cancel_revokes_pass_and_preserves_other_car(self):
        sid = self.insert_session()
        other = self.insert_session("CAR002", 2)
        p.state["bays"] = [1, 1, 0, 0]
        pin = self.client.post(f"/api/admin/pass/{sid}/reveal", headers=self.headers).json["pin"]
        self.assertEqual(self.act(sid).status_code, 200)
        self.assertEqual(self.act(sid).status_code, 409)
        self.assertEqual(p.state["bays"], [0, 1, 0, 0])
        self.assertEqual(self.row(other)["session_status"], "ACTIVE")
        self.assertTrue(self.row(sid)["cancelled_at"])
        conn = p.get_conn()
        try:
            self.assertIsNone(conn.execute("SELECT * FROM driver_passes WHERE session_id=?", (sid,)).fetchone())
        finally:
            conn.close()
        p.init_db()
        history = self.details(sid)["history"]
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["reason"], "Sensor error")
        self.assertNotIn(pin, str(history))
        self.mock_send.assert_not_called()

    def test_pending_recovery_and_conflict(self):
        self.insert_session()
        sid = self.insert_session("CAR002", None)
        p.restore_runtime_state()
        self.assertEqual(self.act(sid, "bay", bay=1).status_code, 409)
        self.assertEqual(self.act(sid, "bay", bay=2).status_code, 200)
        self.assertIsNone(p.state["pending_entry"])
        self.assertEqual(self.row(sid)["bay_number"], 2)

    def test_pending_cancel_and_legacy_guard(self):
        sid = self.insert_session(bay=None)
        p.restore_runtime_state()
        self.assertEqual(self.client.post("/cancel_pending_entry", data={"session_id":sid},
                                          headers=self.headers).status_code, 400)
        self.assertEqual(self.act(sid).status_code, 200)
        self.assertIsNone(p.state["pending_entry"])

    def test_stale_dialog_and_invalid_bay(self):
        sid = self.insert_session()
        p.state["bays"][0] = 1
        version = self.details(sid)["version"]
        for bad in (0, 1, 5, "x"):
            self.assertEqual(self.act(sid, "bay", bay=bad).status_code, 409)
        self.assertEqual(self.act(sid, "bay", bay=3).status_code, 200)
        self.assertEqual(self.act(sid, version=version).status_code, 409)
        self.assertEqual(p.state["bays"], [0, 0, 1, 0])

    def test_reset_preserves_entry_and_blocks_old_payment(self):
        sid = self.prepare_checkout()
        before = self.row(sid)
        self.assertEqual(self.act(sid, "reset").status_code, 200)
        after = self.row(sid)
        self.assertEqual(after["entry_time"], before["entry_time"])
        self.assertEqual(after["session_status"], "ACTIVE")
        self.assertIsNone(after["billing_time"])
        self.assertIsNone(after["parking_fee"])
        self.assertIsNone(p.state["pending_exit"])
        self.assertFalse(p.complete_payment(expected_session_id=sid))
        self.assertEqual(self.details(sid)["history"][0]["prior_fee"], before["parking_fee"])

    def test_cancel_unpaid_checkout(self):
        sid = self.prepare_checkout()
        self.assertEqual(self.act(sid).status_code, 200)
        self.assertIsNone(p.state["pending_exit"])
        self.assertEqual(self.row(sid)["session_status"], "CANCELLED")
        self.mock_send.assert_not_called()

    def test_paid_and_completed_protected(self):
        sid = self.prepare_checkout()
        old = self.details(sid)["version"]
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.assertEqual(self.act(sid, version=old).status_code, 409)
        for action in ("cancel","reset","bay"):
            self.assertEqual(self.act(sid, action, bay=3).status_code, 409)
        self.assertTrue(p.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.act(sid).status_code, 409)

    def test_hardware_occupied_bay_and_no_sensor_override(self):
        sid = self.insert_session()
        self.hardware()
        p.state["bays"] = [0, 1, 0, 0]
        self.assertEqual(self.details(sid)["choices"], [2])
        self.assertEqual(self.act(sid, "bay", bay=3).status_code, 409)
        p.state["last_sensor_at"] -= 10
        self.assertEqual(self.act(sid, "bay", bay=2).status_code, 409)
        self.hardware()
        self.assertEqual(self.act(sid, "bay", bay=2).status_code, 200)
        self.assertIn("unassigned", self.act(sid).json["message"])
        self.assertEqual(p.state["bays"], [0, 1, 0, 0])
        self.mock_send.assert_not_called()

    def test_authorized_exit_requires_clearance(self):
        sid = self.prepare_checkout()
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.hardware()
        def finish():
            return self.client.post("/manual_complete_exit", headers=self.headers,
                                    data={"session_id":sid, "confirm_override":"1"})
        p.state["gate_out"] = 0
        self.assertEqual(finish().status_code, 409)
        p.state["bays"][0] = 0
        p.state["ir2"] = 1
        self.assertEqual(finish().status_code, 409)
        p.state["ir2"] = 0
        p.state["gate_out"] = 1
        self.assertEqual(finish().status_code, 409)
        p.state["gate_out"] = 0
        self.assertEqual(finish().status_code, 302)
        self.assertEqual(self.details(sid)["history"][0]["action"], "Complete exit manually")

    def test_wifi_pending_cancel_disarms_approval_even_when_stale(self):
        sid = self.insert_session(bay=None)
        p.restore_runtime_state()
        self.hardware()
        p.wifi_bridge.arm(p.state["pending_entry"])
        p.state.update(ir1=1, gate_in=0, last_sensor_at=time.monotonic()-20)
        self.assertEqual(self.act(sid).status_code, 200)
        self.assertIsNone(p.state["pending_entry"])
        self.assertEqual(p.wifi_bridge.approvals(p.state), "")
        self.assertEqual(p.state["ir1"], 1)
        self.mock_send.assert_not_called()

    def test_concurrent_replay_records_once(self):
        from concurrent.futures import ThreadPoolExecutor
        sid = self.insert_session()
        version = self.details(sid)["version"]
        def cancel(_):
            client = p.app.test_client()
            with client.session_transaction() as s:
                s.update(is_admin=True, admin_authenticated_at=p._admin_session_now(), _csrf_token="test")
            return client.post(f"/api/admin/sessions/{sid}", headers=self.headers,
                               data=dict(version=version, action="cancel", reason="Other", confirm="1")).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(cancel, range(2))), [200, 409])
        self.assertEqual(len(self.details(sid)["history"]), 1)

    def test_wifi_exit_resend_guard(self):
        sid = self.prepare_checkout()
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.hardware()
        p.state.update(ir2=1, exit_scan_requested=True, gate_out=0)
        def retry():
            return self.client.post("/resend_exit_cmd", headers=self.headers, data={"session_id":sid})
        self.assertEqual(retry().status_code, 302)
        self.assertEqual(retry().status_code, 409)
        self.assertEqual(self.details(sid)["history"][0]["action"], "Request exit resend")
