"""Phase 5C checks using temporary SQLite databases and controlled timestamps."""
import unittest
from contextlib import closing
from unittest.mock import patch

import parking_system as p
from test_concurrency import IsolatedParking


class ForecastEvaluationTests(IsolatedParking, unittest.TestCase):
    target = 1_800_000_000

    def forecast(self, offset=0, horizon=30, predicted=2.5):
        p.log_ai_prediction(1, .25, 12, 0, predicted*25, predicted, 75, "HIGH RISK",
                            horizon, "READY", self.target + offset - horizon*60)

    def observe(self, offset, count):
        p.history_feature(count, self.target + offset, record=True)

    def evaluate(self, offset=60):
        with patch.object(p.time, "time", return_value=self.target + offset):
            p.evaluate_due_predictions()
        return p.get_recent_ai_predictions()[0]

    def test_wait_for_full_window_then_select_closest(self):
        self.forecast()
        self.observe(-8, 1)
        self.assertEqual(self.evaluate(29)["evaluation_status"], "PENDING")
        self.observe(3, 4)
        row = self.evaluate(30)
        self.assertEqual(row["matched_epoch"], self.target + 3)
        self.assertEqual(row["actual_occ_pct"], 100)
        self.assertEqual(row["history_status"], "READY")

    def test_inclusive_edges_and_earlier_tie(self):
        self.forecast()
        self.observe(-30, 2)
        self.observe(30, 3)
        self.assertEqual(self.evaluate()["actual_bays"], 2)

    def test_gap_is_not_zero(self):
        self.forecast()
        self.observe(-31, 1)
        self.observe(31, 4)
        row = self.evaluate()
        self.assertEqual(row["evaluation_status"], "MISSING")
        self.assertIsNone(row["actual_bays"])
        self.assertIsNone(p.forecast_metrics()["mae_bays"])

    def test_restart_uses_each_target_instead_of_current_bays(self):
        self.forecast()
        self.forecast(180)
        self.observe(0, 1)
        self.observe(180, 3)
        p.init_db()
        self.evaluate(7200)
        self.assertEqual([r["actual_bays"] for r in p.get_recent_ai_predictions()], [3, 1])

    def test_results_are_final(self):
        self.forecast()
        self.observe(-10, 0)
        self.assertEqual(self.evaluate()["actual_bays"], 0)
        self.observe(0, 3)
        self.assertEqual(self.evaluate()["actual_bays"], 0)

    def test_source_isolation(self):
        self.forecast()
        with patch.object(p, "USE_SERIAL", True):
            self.forecast()
            self.observe(0, 4)
            self.evaluate()
            self.assertEqual(p.forecast_metrics()["matched"], 1)
        self.assertEqual(p.forecast_metrics()["missing"], 1)
        rows = p.app.test_client().get("/api/ai-forecast-history").get_json()["history"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["evaluation_status"], "MISSING")

    def test_nonstandard_horizon(self):
        self.forecast(horizon=10)
        self.observe(0, 3)
        self.assertEqual(self.evaluate()["actual_bays"], 3)
        self.assertEqual(p.forecast_metrics()["matched"], 0)

    def test_known_errors_and_missing_denominator(self):
        self.forecast()
        self.forecast(120, predicted=3)
        self.forecast(240)
        self.observe(0, 2)
        self.observe(120, 4)
        self.evaluate(400)
        metrics = p.build_admin_payload()["ai_metrics"]
        self.assertEqual(metrics.pop("latest_match")["actual_bays"], 4)
        self.assertEqual(metrics, dict(source="simulation", matched=2, missing=1,
                                      mae_bays=.75, rmse_bays=.791,
                                      persistence_mae_bays=2, brier=.3125))

    def test_only_latest_hundred_resolved(self):
        self.forecast(-120)
        for _ in range(100):
            self.forecast()
        self.observe(0, 2)
        self.evaluate()
        self.assertEqual(p.forecast_metrics()["matched"], 100)
        self.assertEqual(p.forecast_metrics()["missing"], 0)

    def test_legacy_upgrade_preserves_rows_and_excludes_from_metrics(self):
        with closing(p.get_conn()) as c:
            c.execute("DROP TABLE ai_predictions")
            c.execute("""CREATE TABLE ai_predictions (pred_id INTEGER PRIMARY KEY,
                         predicted_at TEXT, horizon_min INTEGER, evaluated_at TEXT,
                         actual_bays INTEGER, pred_bays REAL, occupied_bays INTEGER,
                         prob_full_pct REAL)""")
            c.execute("INSERT INTO ai_predictions VALUES(1,'old',30,'old',4,1,0,10)")
            c.commit()
        p.init_db()
        p.init_db()
        row = self.evaluate()
        self.assertEqual(row["evaluation_status"], "LEGACY")
        self.assertEqual(row["actual_bays"], 4)
        self.assertEqual(p.forecast_metrics()["matched"], 0)

    def test_admin_summary_rendered_and_private(self):
        client = p.app.test_client()
        self.assertEqual(client.get("/api/admin/status").status_code, 401)
        with client.session_transaction() as session:
            session.update(is_admin=True, admin_authenticated_at=p.time.time())
        self.forecast()
        self.observe(0, 2)
        self.evaluate()
        self.assertIn("MAE 0.5 bays", client.get("/admin").text)
        self.assertEqual(client.get("/api/admin/status").get_json()["ai_metrics"]["matched"], 1)
