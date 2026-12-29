"""Flask test-client checks for current access rules and admin feedback."""
import unittest
from unittest.mock import patch

import parking_system as parking
from test_concurrency import IsolatedParking


class ApiSecurityTests(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(parking.app.config, {"TESTING": True, "SESSION_COOKIE_SECURE": False}))
        self.client = parking.app.test_client()
        self.csrf = "phase3-test-token"
        self.ajax = {"X-Requested-With": "XMLHttpRequest", "X-CSRF-Token": self.csrf}

    def session(self, admin=False):
        with self.client.session_transaction() as session:
            session["_csrf_token"] = self.csrf
            if admin:
                session["is_admin"] = True
                session["admin_authenticated_at"] = parking._admin_session_now()

    def post_admin(self, route, **data):
        return self.client.post(route, data=data, headers=self.ajax)

    def test_admin_pages_require_authentication(self):
        for route in ("/admin", "/api/admin/status"):
            with self.subTest(route=route):
                r = self.client.get(route)
                if route.startswith("/api/"):
                    self.assertEqual(r.status_code, 401)
                    self.assertIn("error", r.json)
                else:
                    self.assertEqual(r.status_code, 302)
                    self.assertIn("/admin/login", r.location)

    def test_all_admin_actions_require_authentication_even_with_csrf(self):
        self.session()
        for route in ("/sim_entry", "/sim_exit", "/confirm_pay", "/sim_exit_clear",
                      "/manual_complete_exit", "/assign_pending_bay", "/cancel_pending_entry",
                      "/resend_exit_cmd", "/set_hour", "/admin/logout"):
            with self.subTest(route=route):
                r = self.post_admin(route, session_id=1, vehicle_id="CAR001", bay=1)
                self.assertEqual(r.status_code, 401)
                self.assertIn("error", r.json)
        self.mock_send.assert_not_called()
        self.mock_sync.assert_not_called()

    def test_csrf_missing_or_wrong_is_rejected(self):
        self.session(admin=True)
        for headers in ({}, {"X-CSRF-Token": "wrong"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.post("/confirm_pay", data={"session_id": 1}, headers=headers).status_code, 400)
                self.assertEqual(self.client.post("/api/payment/CAR001", json={"session_id": 1}, headers=headers).status_code, 400)
                self.assertEqual(self.client.post("/scan/entry", json={"vehicle_id": "CAR001"}, headers=headers).status_code, 400)
        self.mock_send.assert_not_called()

    def test_invalid_vehicle_id_is_rejected(self):
        self.session()
        self.assertEqual(self.client.get("/api/session/UNKNOWN").status_code, 400)
        self.assertEqual(self.client.post("/api/payment/UNKNOWN", json={"session_id": 1}, headers=self.ajax).status_code, 400)
        self.assertEqual(self.client.post("/scan/entry", json={"vehicle_id": "UNKNOWN"}, headers=self.ajax).status_code, 400)

    def test_payment_requires_valid_session_and_matching_vehicle(self):
        sid = self.prepare_checkout()
        self.session(admin=True)
        pin = self.post_admin(f"/api/admin/pass/{sid}/reveal").json["pin"]
        with self.client.session_transaction() as browser:
            browser.pop("is_admin")
        self.assertEqual(self.client.post("/api/driver/unlock", headers=self.ajax,
                         json={"vehicle_id":"CAR001", "pin":pin}).status_code, 200)
        for data in ({}, {"session_id": "invalid"}):
            self.assertEqual(self.client.post("/api/payment/CAR001", json=data, headers=self.ajax).status_code, 400)
        self.assertEqual(self.client.post("/api/payment/CAR002", json={"session_id": sid}, headers=self.ajax).status_code, 403)
        self.assertEqual(self.client.post("/api/payment/CAR001", json={"session_id": sid+99}, headers=self.ajax).status_code, 403)
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")
        self.mock_send.assert_not_called()

    def test_driver_payment_success_then_replay_rejected(self):
        sid = self.prepare_checkout()
        self.session(admin=True)
        pin = self.post_admin(f"/api/admin/pass/{sid}/reveal").json["pin"]
        with self.client.session_transaction() as browser:
            browser.pop("is_admin")
        self.assertEqual(self.client.post("/api/driver/unlock", headers=self.ajax,
                         json={"vehicle_id":"CAR001", "pin":pin}).status_code, 200)
        r = self.client.post("/api/payment/CAR001", json={"session_id": sid}, headers=self.ajax)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["success"])
        self.assertEqual(self.client.post("/api/payment/CAR001", json={"session_id": sid}, headers=self.ajax).status_code, 409)
        self.assertEqual(self.row(sid)["session_status"], "EXIT_AUTHORIZED")
        self.assertEqual(self.mock_send.call_count, 2)

    def test_hardware_mode_disables_simulation_actions(self):
        self.session(admin=True)
        with patch.object(parking, "USE_SERIAL", True):
            for route in ("/sim_entry", "/sim_exit", "/sim_exit_clear"):
                self.assertEqual(self.post_admin(route, vehicle_id="CAR001", bay=1, session_id=1).status_code, 403)
        self.mock_send.assert_not_called()

    def test_hardware_gate_requires_detection(self):
        self.session()
        with patch.object(parking, "USE_SERIAL", True):
            for gate in ("entry", "exit"):
                self.assertEqual(self.client.post("/scan/"+gate, json={"vehicle_id": "CAR001"}, headers=self.ajax).status_code, 409)
        self.mock_send.assert_not_called()

    def test_admin_payment_feedback_success_and_rejection(self):
        sid = self.prepare_checkout()
        self.session(admin=True)
        r = self.post_admin("/confirm_pay", session_id=sid + 999)
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])
        self.assertIn("Payment rejected", r.json["action_message"])
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")
        r = self.post_admin("/confirm_pay", session_id=sid)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertIn("Payment confirmed", r.json["action_message"])
        self.assertEqual(r.json["state"]["exit_authorized"]["session_id"], sid)

    def test_admin_entry_feedback_including_duplicate(self):
        self.session(admin=True)
        # Suppress delayed simulation gate-close thread; no test leaks a worker.
        with patch.object(parking.threading, "Thread"):
            r = self.post_admin("/sim_entry", vehicle_id="CAR001", bay=1)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        r = self.post_admin("/sim_entry", vehicle_id="CAR002", bay=1)
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])
        self.assertEqual(r.json["state"]["bays"], [1, 0, 0, 0])

    def test_admin_assignment_feedback_and_stale_session(self):
        sid = self.insert_session(bay=None)
        parking.restore_runtime_state()
        self.session(admin=True)
        r = self.post_admin("/assign_pending_bay", session_id=sid+1, bay=2)
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])
        r = self.post_admin("/assign_pending_bay", session_id=sid, bay=2)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(self.row(sid)["bay_number"], 2)

    def test_admin_cancel_feedback_success_and_replay(self):
        sid = self.insert_session(bay=None)
        parking.restore_runtime_state()
        self.session(admin=True)
        r = self.post_admin("/cancel_pending_entry", session_id=sid, confirm="1", reason="Sensor error")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(self.row(sid)["session_status"], "CANCELLED")
        r = self.post_admin("/cancel_pending_entry", session_id=sid, confirm="1", reason="Sensor error")
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])

    def test_admin_exit_and_resend_feedback(self):
        sid = self.prepare_checkout()
        self.session(admin=True)
        for route in ("/sim_exit_clear", "/resend_exit_cmd"):
            r = self.post_admin(route, session_id=sid)
            self.assertEqual(r.status_code, 409)
            self.assertFalse(r.json["action_success"])
        self.assertTrue(parking.complete_payment(expected_session_id=sid))
        r = self.post_admin("/resend_exit_cmd", session_id=sid)
        self.assertEqual(r.status_code, 200)
        self.assertIn("acknowledgement", r.json["action_message"])
        r = self.post_admin("/sim_exit_clear", session_id=sid)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(self.row(sid)["session_status"], "COMPLETED")

    def test_manual_exit_requires_confirmation(self):
        self.session(admin=True)
        r = self.post_admin("/manual_complete_exit", session_id=1)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json["action_success"])
        r = self.post_admin("/manual_complete_exit", session_id=1, confirm_override=1)
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])

    def test_set_hour_feedback(self):
        self.session(admin=True)
        r = self.post_admin("/set_hour", sim_hour="not-a-number")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json["action_success"])
        r = self.post_admin("/set_hour", sim_hour="12.5")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(parking.state["sim_hour"], 12.5)

    def test_admin_non_ajax_rejection_is_not_success_redirect(self):
        self.session(admin=True)
        r = self.client.post("/confirm_pay", data={"session_id": 1, "csrf_token": self.csrf})
        self.assertEqual(r.status_code, 409)
        self.assertIn(b"Payment rejected", r.data)

    def test_simulated_exit_feedback_success_and_busy(self):
        sid = self.insert_session()
        parking.restore_runtime_state()
        self.session(admin=True)
        r = self.post_admin("/sim_exit", vehicle_id="CAR001")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(self.row(sid)["session_status"], "PAYMENT_PENDING")
        r = self.post_admin("/sim_exit", vehicle_id="CAR001")
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json["action_success"])

    def test_admin_login_with_real_csrf_and_logout(self):
        with patch.object(parking, "ADMIN_PASSWORD", "temporary-test-password"):
            page = self.client.get("/admin/login")
            self.assertEqual(page.status_code, 200)
            with self.client.session_transaction() as session:
                token = session["_csrf_token"]
            result = self.client.post("/admin/login", data={
                "password": "temporary-test-password", "csrf_token": token,
            })
            self.assertEqual(result.status_code, 302)
            with self.client.session_transaction() as session:
                self.assertTrue(session["is_admin"])
                self.assertNotEqual(session["_csrf_token"], token)
                token = session["_csrf_token"]
            dashboard = self.client.get("/admin")
            self.assertEqual(dashboard.status_code, 200)
            self.assertIn(b'id="admin-action-result"', dashboard.data)
            self.assertEqual(self.client.post("/admin/logout", data={"csrf_token": token}).status_code, 302)
            self.assertEqual(self.client.get("/admin").status_code, 302)

    def test_admin_manual_exit_success(self):
        sid = self.prepare_checkout()
        self.assertTrue(parking.complete_payment(expected_session_id=sid))
        self.session(admin=True)
        r = self.post_admin("/manual_complete_exit", session_id=sid, confirm_override=1)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json["action_success"])
        self.assertEqual(self.row(sid)["session_status"], "COMPLETED")
