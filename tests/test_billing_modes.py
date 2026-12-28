"""Session billing, administrative controls and upgrade behavior."""
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from unittest.mock import patch

import parking_system as p
from test_concurrency import IsolatedParking


class BillingTests(IsolatedParking, unittest.TestCase):
    url = "/admin/billing-mode"
    headers = {"X-Requested-With": "XMLHttpRequest", "X-CSRF-Token": "test"}

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.enterContext(patch.object(p.threading, "Thread"))
        self.client = p.app.test_client()
        with self.client.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=p._admin_session_now(), _csrf_token="test")

    def save(self, mode):
        reply = self.client.post(self.url, data={"billing_mode": mode}, headers=self.headers)
        self.assertEqual(reply.status_code, 200)
        self.assertTrue(reply.json["action_success"])
        self.assertEqual(reply.json["demo"], mode == "demo")

    def checkout(self, elapsed):
        row = p.get_sessions()[0]
        start = datetime.fromisoformat(row["entry_time"])
        with patch.object(p, "datetime", wraps=datetime) as clock:
            clock.now.return_value = start + timedelta(seconds=elapsed)
            self.assertTrue(p.prepare_exit(row["vehicle_id"]))
        return self.row(row["session_id"])

    def test_requires_admin(self):
        with self.client.session_transaction() as s:
            s.clear()
            s["_csrf_token"] = "test"
        r = self.client.post(self.url, data={"billing_mode": "real"}, headers=self.headers)
        self.assertEqual(r.status_code, 401)
        self.assertTrue(p.demo_billing_enabled())

    def test_csrf_and_invalid_input(self):
        for data, headers in [({"billing_mode": "real"}, {}), ({}, self.headers),
                              ({"billing_mode": "other"}, self.headers)]:
            self.assertEqual(self.client.post(self.url, data=data, headers=headers).status_code, 400)
        self.assertTrue(p.demo_billing_enabled())

    def test_demo_entry_keeps_rate_after_switch(self):
        self.assertTrue(p.record_entry("CAR001", 1))
        self.save("real")
        row = self.checkout(600)
        self.assertEqual((row["duration_minutes"], row["parking_fee"]), (3600, 120))

    def test_real_entry_keeps_rate_after_switch_and_restart(self):
        self.save("real")
        p.init_db()
        self.assertFalse(p.demo_billing_enabled())
        self.assertTrue(p.record_entry("CAR001", 1))
        self.save("demo")
        p.init_db()
        p.restore_runtime_state()
        row = self.checkout(600)
        self.assertEqual((row["duration_minutes"], row["parking_fee"]), (10, 0))
        self.save("real")
        self.assertEqual(self.row(row["session_id"])["parking_fee"], 0)

    def test_real_one_hour(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(3600)["parking_fee"], 0)

    def test_real_started_second_hour(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(3601)["parking_fee"], 0)

    def test_pending_scan_keeps_original_mode(self):
        self.save("real")
        self.assertTrue(p.handle_hardware_entry_scan("CAR001"))
        sid = p.state["pending_entry"]["session_id"]
        self.save("demo")
        self.assertTrue(p.assign_bay_to_pending_entry(sid, "CAR001", 1))
        self.assertEqual(self.row(sid)["billing_mode"], "real")

    def test_both_modes_render_and_refresh(self):
        self.assertTrue(p.record_entry("CAR001", 1))
        self.save("real")
        self.assertTrue(p.record_entry("CAR002", 2))
        page = self.client.get("/admin").text
        self.assertIn('value="real" selected', page)
        for mode in ("demo", "real"):
            self.assertIn(f'data-billing="{mode}"', page)
        rows = self.client.get("/api/admin/status").json["rows"]
        self.assertEqual([r["billing_mode"] for r in rows], ["real", "demo"])

    def test_upgrade_preserves_billed_and_open_sessions(self):
        paid = self.insert_session(status="COMPLETED", payment="PAID")
        active = self.insert_session("CAR002", 2)
        with closing(p.get_conn()) as db:
            db.execute("DROP TABLE billing_settings")
            db.execute("ALTER TABLE parking_sessions DROP COLUMN billing_mode")
        p.init_db()
        self.save("real")
        p.init_db()
        self.assertEqual(self.row(active)["billing_mode"], "demo")
        self.assertEqual(self.row(paid)["parking_fee"], 2)
        self.assertEqual(self.row(paid)["payment_status"], "PAID")

    def test_forecast_uses_real_elapsed_time_in_both_modes(self):
        for mode in ["demo", "real"]:
            self.save(mode)
            p.log_ai_prediction(0, 0, 12, 0, 0, 0, 0, "LOW RISK", issued_at=10000)
            with closing(p.get_conn()) as db:
                record = db.execute("SELECT sim_mode, target_epoch, forecast_source FROM ai_predictions "
                                    "ORDER BY pred_id DESC LIMIT 1").fetchone()
            self.assertEqual(tuple(record), (int(mode == "demo"), 11800, "simulation"))

    def test_driver_sees_session_mode_after_admin_changes_default(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        sid = p.get_sessions()[0]["session_id"]
        pin = self.client.post(f"/api/admin/pass/{sid}/reveal", headers=self.headers).json["pin"]
        self.save("demo")
        driver = p.app.test_client()
        with driver.session_transaction() as session:
            session["_csrf_token"] = "test"
        reply = driver.post("/api/driver/unlock", headers=self.headers,
                            json={"vehicle_id": "CAR001", "pin": pin})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(driver.get("/api/session/CAR001").json["billing_mode"], "real")

    def test_short_stay_includes_seconds_on_both_pages(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        sid = p.get_sessions()[0]["session_id"]
        pin = self.client.post(f"/api/admin/pass/{sid}/reveal", headers=self.headers).json["pin"]
        driver = p.app.test_client()
        with driver.session_transaction() as session:
            session["_csrf_token"] = "test"
        driver.post("/api/driver/unlock", headers=self.headers,
                    json={"vehicle_id": "CAR001", "pin": pin})
        row = self.checkout(40)
        self.assertAlmostEqual(row["duration_minutes"] * 60, 40)
        self.assertIn("00:00:40", self.client.get("/admin").text)
        self.assertEqual(driver.get("/api/session/CAR001").json["duration_display"], "00:00:40")

    def test_exact_elapsed_time_survives_legacy_rounding_and_restart(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        row = self.checkout(68)
        self.assertEqual(p.get_sessions()[0]["duration_display"], "00:01:08")
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE parking_sessions SET duration_minutes=1.1, parking_fee=2, session_status='PAYMENT_PENDING', payment_status='UNPAID' WHERE session_id=?",
                       (row["session_id"],))
        p.restore_runtime_state()
        data = self.client.get("/api/admin/status").json
        self.assertEqual(data["rows"][0]["duration_display"], "00:01:08")
        self.assertEqual(data["state"]["pending_exit"]["duration_display"], "00:01:08")
        self.assertEqual(data["state"]["pending_exit"]["fee"], 2)

    def test_free_before_two_hours_and_clearance_required(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.mock_send.reset_mock()
        row = self.checkout(7199)
        self.assertEqual(row["parking_fee"], 0)
        self.assertIsNone(row["payment_time"])
        self.assertEqual(row["session_status"], "EXIT_AUTHORIZED")
        self.assertIsNone(p.state["pending_exit"])
        self.assertTrue(p.state["exit_authorized"]["free"])
        self.assertEqual(p.state["bays"][0], 1)
        self.assertFalse(p.prepare_exit("CAR001"))
        self.assertFalse(p.complete_payment())
        self.assertEqual(sum(c.args == ("C:OUT_OK,CAR001",) for c in self.mock_send.call_args_list), 1)
        p.init_db()
        p.restore_runtime_state()
        self.assertTrue(p.state["exit_authorized"]["free"])
        self.assertIn("Free parking", self.client.get("/admin").text)
        self.assertTrue(p.finalize_exit(expected_session_id=row["session_id"]))
        self.assertEqual(p.state["bays"][0], 0)

    def test_first_charge_at_two_hours(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        row = self.checkout(7200)
        self.assertEqual(row["parking_fee"], 2)
        self.assertEqual(row["session_status"], "PAYMENT_PENDING")
        self.assertIsNone(p.state["exit_authorized"])
        self.assertEqual(p.state["pending_exit"]["duration_display"], "02:00:00")
        self.assertTrue(p.complete_payment(expected_session_id=row["session_id"]))

    def test_three_hours(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(10800)["parking_fee"], 4)

    def test_three_hours_plus_one_second(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(10801)["parking_fee"], 4)

    def test_real_7201_seconds(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(7201)["parking_fee"], 2)

    def test_real_10799_seconds(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(10799)["parking_fee"], 2)

    def test_real_14399_seconds(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(14399)["parking_fee"], 4)

    def test_real_14400_seconds(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(14400)["parking_fee"], 6)

    def test_real_14401_seconds(self):
        self.save("real")
        self.assertTrue(p.record_entry("CAR001", 1))
        self.assertEqual(self.checkout(14401)["parking_fee"], 6)
