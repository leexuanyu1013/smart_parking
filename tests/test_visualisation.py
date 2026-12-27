"""Dashboard data and display contracts using temporary databases."""
import time
import unittest
from unittest.mock import patch
import parking_system as p
from test_concurrency import IsolatedParking


class VisualisationTests(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = p.app.test_client()
        self.now = int(time.time())

    def chart(self):
        return self.client.get("/api/ai-forecast-history").get_json()

    def log(self, age, count=None):
        issued = self.now - age
        p.log_ai_prediction(1, 0, 12, 0, 50, 2, 10, "LOW", issued_at=issued)
        if count is not None:
            p.history_feature(count, issued + 1800, record=True)

    def test_matched_survives_twelve_newer_pending(self):
        self.log(2200, 0)
        for i in range(12):
            self.log(120-i)
        p.evaluate_due_predictions()
        data = self.chart()
        self.assertEqual(len(data["history"]), 12)
        self.assertTrue(all(r["evaluation_status"] == "PENDING" for r in data["history"]))
        self.assertEqual([r["actual_bays"] for r in data["matched"]], [0])

    def test_matched_omits_missing_and_other_sources(self):
        self.log(2300)
        with patch.object(p, "USE_SERIAL", True):
            self.log(2300, 4)
            p.evaluate_due_predictions()
            self.assertEqual(self.chart()["matched"][0]["actual_bays"], 4)
        self.assertEqual(self.chart()["matched"], [])
        self.assertEqual(self.chart()["source"], "simulation")

    def test_latest_twelve_in_chronological_order(self):
        for i in range(14):
            self.log(4000-i*100, i%5)
        p.evaluate_due_predictions()
        self.assertEqual([r["pred_id"] for r in self.chart()["matched"]], list(range(3,15)))

    def test_public_switch_without_admin_data(self):
        html = self.client.get("/").text
        self.assertIn('id="trend-matched"', html)
        self.assertNotIn('id="demo-plot"', html)
        self.assertEqual(self.chart()["matched"], [])

    def test_admin_cards_and_slots(self):
        with self.client.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=self.now)
        page = self.client.get("/admin").text
        self.assertEqual(page.count('class="demo-slot"'), 4)
        for key in ("mae_bays", "persistence_mae_bays", "rmse_bays", "brier"):
            self.assertIn(f'id="score-{key}"', page)
        self.assertIn('id="demo-plot"', page)

    def test_no_future_samples_even_after_reload(self):
        run = dict(start=100, scenario="filling", predicted=2.55, probability=7.6)
        with patch.object(p, "_demo_run", run), patch.object(p.time, "monotonic") as clock:
            for delta in [0, 4.9, 5, 19, 25, 30, 200]:
                clock.return_value = 100 + delta
                data = p._demo_snapshot()
                self.assertEqual(len(data["samples"]), min(7, 1+int(delta//5)))
                self.assertEqual(data["samples"][-1], data["observed"])
                self.assertEqual(data["error"], 1.45 if delta >= 30 else None)
