"""Real Flask routes with isolated SQLite, driver and administrator browsers."""
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import parking_system as p
from test_concurrency import IsolatedParking


class DriverPinTests(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.admin = p.app.test_client()
        self.driver = p.app.test_client()
        self.headers = {"X-CSRF-Token": "test-csrf"}
        for client in (self.admin, self.driver):
            with client.session_transaction() as browser:
                browser["_csrf_token"] = "test-csrf"
                if client is self.admin:
                    browser.update(is_admin=True, admin_authenticated_at=time.time())

    def issue(self, sid, action="reveal"):
        return self.admin.post(f"/api/admin/pass/{sid}/{action}", headers=self.headers)

    def unlock(self, pin, vid="CAR001"):
        return self.driver.post("/api/driver/unlock", headers=self.headers,
                                json={"vehicle_id": vid, "pin": pin})

    def pay(self, sid):
        return self.driver.post("/api/payment/CAR001", headers=self.headers, json={"session_id": sid})

    def test_legacy_session_and_migration(self):
        sid = self.insert_session()
        p.init_db()
        self.assertEqual(self.row(sid)["session_status"], "ACTIVE")
        pin = self.issue(sid).json["pin"]
        p.init_db()
        self.assertEqual(self.unlock(pin).status_code, 200)
        self.assertEqual(self.driver.get("/api/session/CAR001").json["session_id"], sid)

    def test_simulation_issues_once_and_admin_ui(self):
        with patch.object(p.threading, "Thread"):
            self.assertTrue(p.record_entry("CAR001", 1))
        sid = p.get_sessions()[0]["session_id"]
        self.assertIn(b"Driver PIN", self.admin.get("/admin").data)
        r = self.issue(sid)
        self.assertRegex(r.json["pin"], r"^[0-9]{6}$")
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertEqual(self.issue(sid).status_code, 409)
        self.assertNotIn(b"verifier", self.admin.get("/api/admin/status").data)
        self.assertIn(b'driver-pin', self.driver.get("/my-parking").data)

    def test_no_access_from_id_or_session_alone(self):
        sid = self.prepare_checkout()
        self.issue(sid)
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)
        self.assertEqual(self.pay(sid).status_code, 403)
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")
        self.mock_send.assert_not_called()

    def test_admin_and_csrf_required(self):
        sid = self.insert_session()
        for action in ("reveal", "replace"):
            path = f"/api/admin/pass/{sid}/{action}"
            self.assertEqual(self.driver.post(path, headers=self.headers).status_code, 401)
            self.assertEqual(self.admin.post(path).status_code, 400)
        for path in ("/api/driver/unlock", "/api/driver/lock"):
            self.assertEqual(self.driver.post(path).status_code, 400)

    def test_vehicle_scope_and_expiry(self):
        sid = self.insert_session()
        self.insert_session("CAR002", 2)
        self.unlock(self.issue(sid).json["pin"])
        self.assertEqual(self.driver.get("/api/session/CAR002").status_code, 403)
        with self.driver.session_transaction() as browser:
            grant = browser["driver_pass"]
            browser["driver_pass"] = grant[:3] + [time.time()-1]
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)

    def test_replacement_revokes_browser_and_payment(self):
        sid = self.prepare_checkout()
        pin = self.issue(sid).json["pin"]
        self.unlock(pin)
        with self.driver.session_transaction() as browser:
            version = browser["driver_pass"][2]
        new = self.issue(sid, "replace").json["pin"]
        self.assertNotEqual(new, pin)
        self.assertEqual(self.pay(sid).status_code, 403)
        self.assertFalse(p.complete_payment("Driver Portal", sid, driver_version=version))
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)
        self.assertEqual(self.unlock(pin).status_code, 403)
        self.assertEqual(self.unlock(new).status_code, 200)
        self.assertEqual(self.pay(sid).status_code, 200)

    def test_completion_and_next_session(self):
        sid = self.prepare_checkout()
        pin = self.issue(sid).json["pin"]
        self.unlock(pin)
        self.assertEqual(self.pay(sid).status_code, 200)
        self.assertEqual(self.driver.get("/api/session/CAR001").json["session_status"], "EXIT_AUTHORIZED")
        self.assertTrue(p.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.issue(sid, "replace").status_code, 409)
        self.insert_session()
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)
        self.assertEqual(self.unlock(pin).status_code, 403)

    def test_scanned_entry_cancellation(self):
        with patch.object(p.threading, "Thread"):
            self.assertTrue(p.handle_hardware_entry_scan("CAR001"))
        sid = p.state["pending_entry"]["session_id"]
        pin = self.issue(sid).json["pin"]
        self.assertEqual(self.unlock(pin).status_code, 200)
        self.assertTrue(p.cancel_pending_entry(expected_session_id=sid))
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)
        self.assertEqual(self.unlock(pin).status_code, 403)

    def test_public_occupancy_hides_vehicle(self):
        self.insert_session()
        p.restore_runtime_state()
        self.assertNotIn(b"CAR001", self.driver.get("/").data)
        data = self.driver.get("/api/status").json
        self.assertEqual(data["vehicles_by_bay"], {})
        self.assertEqual(data["occupied"], 1)

    def test_cooldown_and_recovery(self):
        sid = self.insert_session()
        pin = self.issue(sid).json["pin"]
        wrong = "000000" if pin != "000000" else "999999"
        for _ in range(5):
            self.assertEqual(self.unlock(wrong).status_code, 403)
        self.assertEqual(self.unlock(pin).status_code, 403)
        with patch.object(p.time, "time", return_value=time.time()+301):
            self.assertEqual(self.unlock(pin).status_code, 200)

    def test_lock_and_resume(self):
        sid = self.insert_session()
        self.unlock(self.issue(sid).json["pin"])
        self.assertIn(b'currentId = "CAR001"', self.driver.get("/my-parking").data)
        self.assertEqual(self.driver.post("/api/driver/lock", headers=self.headers).status_code, 200)
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)

    def test_one_concurrent_reveal(self):
        sid = self.insert_session()
        def reveal(_):
            client = p.app.test_client()
            with client.session_transaction() as browser:
                browser.update(_csrf_token="test-csrf", is_admin=True, admin_authenticated_at=time.time())
            return client.post(f"/api/admin/pass/{sid}/reveal", headers=self.headers).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(reveal, range(2)), [200, 409])
