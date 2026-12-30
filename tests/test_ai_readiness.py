"""Admin readiness reads real samples without altering training or evaluation."""
import unittest
from unittest.mock import patch
import parking_system as p
from test_concurrency import IsolatedParking


class Readiness(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.now = 1800000000
        self.enterContext(patch.object(p.time, "time", return_value=self.now))
        self.enterContext(patch.object(p, "USE_WIFI", False))
        self.enterContext(patch.object(p, "QUICK_DEMO", True))

    def add(self, age):
        p.history_feature(1, self.now-age, record=True)

    def test_no_side_effects(self):
        for _ in range(2):
            r = p.ai_readiness()
            self.assertEqual(r["status"], "WAITING FOR SAMPLE")
            self.assertIsNone(r["countdown"])
            self.assertEqual((r["samples"], r["pending"]), (0, 0))

    def test_thresholds(self):
        for age in (0, 1199, 1200, 1769, 1770, 1800, 1830):
            self.add(age)
            r = p.ai_readiness()
            self.assertEqual(r["status"], p.history_feature(1, self.now)[1])
            self.assertEqual(r["countdown"], max(0, 1770-age))

    def test_restart_and_clock_independence(self):
        self.add(1500)
        self.add(0)
        p.init_db()
        with patch.object(p, "DEMO_TIME_SCALE", False), patch.dict(p.state, sim_hour=15):
            self.assertEqual(p.ai_readiness()["countdown"], 270)

    def test_exclude_old_and_future(self):
        for age in (1831, 10, -1):
            self.add(age)
        r = p.ai_readiness()
        self.assertEqual((r["samples"], r["countdown"]), (1, 1760))

    def test_pause_after_gap(self):
        self.add(1800)
        self.assertEqual(p.ai_readiness()["status"], "SAMPLING PAUSED")
        self.add(0)
        with patch.object(p, "ai_load_status", "UNAVAILABLE"):
            r = p.ai_readiness()
            self.assertEqual((r["status"], r["model"]), ("READY", "UNAVAILABLE"))

    def test_wifi_disconnect_and_recovery(self):
        self.add(1800)
        p.USE_SERIAL = p.USE_WIFI = True
        with patch.object(p.time, "monotonic", return_value=30), patch.dict(
                p.state, hw_synced=True, last_sensor_at=20):
            self.add(0)
            r = p.ai_readiness()
            self.assertEqual((r["samples"],r["status"]), (1,"WAITING FOR SENSORS"))
            self.assertIsNone(r["countdown"])
            p.state["last_sensor_at"] = 30
            self.assertEqual(p.ai_readiness()["status"], "WARMING UP")
            self.add(1800)
            self.assertEqual(p.ai_readiness()["status"], "READY")

    def test_pending_scope(self):
        for horizon in (30, 60):
            p.log_ai_prediction(1,.25,12,0,50,2,75,"HIGH RISK",horizon,"READY",self.now)
        self.assertEqual(p.ai_readiness()["pending"], 1)
        p.USE_SERIAL = True
        self.assertEqual(p.ai_readiness()["pending"], 0)

    def test_admin_only(self):
        client = p.app.test_client()
        self.assertNotIn("readiness", client.get("/api/status").json)
        with client.session_transaction() as session:
            session.update(is_admin=True, admin_authenticated_at=p._admin_session_now())
        self.assertIn('id="ai-readiness"', client.get("/admin").text)
        self.assertTrue(client.get("/api/admin/status").json["readiness"]["quick"])
