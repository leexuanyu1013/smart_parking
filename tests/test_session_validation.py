"""Phase 3D.4 and 3E regression checks using separate browser sessions."""
import time
import unittest
from unittest.mock import patch

import parking_system as p
from test_concurrency import IsolatedParking


class SessionValidation(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.admin = p.app.test_client()
        self.driver = p.app.test_client()
        self.scanner = p.app.test_client()
        self.headers = {"X-CSRF-Token": "test-token"}
        for client in (self.admin, self.driver, self.scanner):
            with client.session_transaction() as browser:
                browser["_csrf_token"] = "test-token"
                if client is self.admin:
                    browser.update(is_admin=True, admin_authenticated_at=time.time())
                    browser.permanent = True

    def unlock(self, sid):
        response = self.admin.post(f"/api/admin/pass/{sid}/reveal", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        response = self.driver.post("/api/driver/unlock", headers=self.headers,
                                    json={"vehicle_id": "CAR001", "pin": response.json["pin"]})
        self.assertEqual(response.status_code, 200)

    def test_public_scanner_flow_through_payment_and_clearance(self):
        with patch.object(p.threading, "Thread"):
            entered = self.scanner.post("/scan/entry", headers=self.headers, json={"vehicle_id": "CAR001"})
        self.assertEqual(entered.status_code, 200)
        sid = p.state["pending_entry"]["session_id"]
        self.assertEqual(self.admin.post("/assign_pending_bay", headers=self.headers,
                                         data={"session_id": sid, "bay": 1}).status_code, 302)
        self.unlock(sid)
        self.assertEqual(self.scanner.get("/api/session/CAR001").status_code, 403)
        self.assertEqual(self.scanner.post("/scan/exit", headers=self.headers,
                                           json={"vehicle_id": "CAR001"}).status_code, 200)
        self.assertEqual(self.driver.post("/api/payment/CAR001", headers=self.headers,
                                          json={"session_id": sid}).status_code, 200)
        self.assertEqual(self.row(sid)["session_status"], "EXIT_AUTHORIZED")
        self.assertEqual(p.state["bays"][0], 1)
        self.assertEqual(self.admin.post("/sim_exit_clear", headers=self.headers,
                                         data={"session_id": sid}).status_code, 302)
        self.assertEqual(self.row(sid)["session_status"], "COMPLETED")
        self.assertEqual(p.state["bays"][0], 0)
        self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)

    def test_replacement_prevents_stale_browser_resume(self):
        sid = self.insert_session()
        self.unlock(sid)
        self.assertEqual(self.admin.post(f"/api/admin/pass/{sid}/replace", headers=self.headers).status_code, 200)
        self.assertNotIn(b'currentId = "CAR001"', self.driver.get("/my-parking").data)
        with self.driver.session_transaction() as browser:
            self.assertNotIn("driver_pass", browser)

    def test_invalid_cookie_shape_is_cleared(self):
        for value in (True, ["CAR001"], ["CAR001", 1, "x", "expired"]):
            with self.driver.session_transaction() as browser:
                browser["driver_pass"] = value
            self.assertEqual(self.driver.get("/api/session/CAR001").status_code, 403)
            self.assertEqual(self.driver.get("/my-parking").status_code, 200)
            with self.driver.session_transaction() as browser:
                self.assertNotIn("driver_pass", browser)

    def test_admin_poll_does_not_reissue_cookie(self):
        self.assertNotIn("Set-Cookie", self.admin.get("/api/admin/status").headers)

    def test_rejected_payment_ids_leave_checkout_unchanged(self):
        sid = self.prepare_checkout()
        self.unlock(sid)
        for bad in (True, False, sid + 0.5, 0, -1, 2**63, "1_0", "1.0", [], {}):
            response = self.driver.post("/api/payment/CAR001", headers=self.headers, json={"session_id": bad})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")
        self.mock_send.assert_not_called()

    def test_invalid_admin_session_id_is_rejected(self):
        for route in ("/confirm_pay", "/cancel_pending_entry", "/resend_exit_cmd", "/sim_exit_clear",
                      "/assign_pending_bay", "/manual_complete_exit"):
            self.assertEqual(self.admin.post(route, data={"session_id": str(2**63)},
                                             headers=self.headers).status_code, 400)

    def test_simulator_rejects_unknown_vehicles(self):
        for route in ("/sim_entry", "/sim_exit"):
            self.assertEqual(self.admin.post(route, data={"vehicle_id": "CAR005", "bay": 1},
                                             headers=self.headers).status_code, 400)
        self.assertEqual(p.get_sessions(), [])

    def test_response_headers_include_csrf_errors_and_scanner(self):
        for response in (self.scanner.get("/scan"), self.driver.get("/my-parking"),
                         self.admin.get("/admin"), self.driver.post("/api/driver/unlock"),
                         self.driver.get("/api/session/CAR001")):
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Referrer-Policy"], "same-origin")

    def test_oversized_request_rejected(self):
        r = self.driver.post("/api/driver/unlock", json={"pin": "0"*65536}, headers=self.headers)
        self.assertEqual(r.status_code, 413)
        self.assertIn("error", r.json)

    def test_api_errors_preserve_allowed_methods(self):
        self.assertEqual(self.driver.get("/api/missing").status_code, 404)
        r = self.driver.get("/api/driver/unlock")
        self.assertEqual(r.status_code, 405)
        self.assertIn("POST", r.headers["Allow"])
        self.assertIn("error", r.json)
