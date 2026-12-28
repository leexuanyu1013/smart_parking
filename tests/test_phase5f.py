"""Checks for offline scores, saved-model parity and isolated database auditing."""
import io
import sqlite3
import time
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import parking_system as p
import validate_phase5f as v
from test_concurrency import IsolatedParking


class ValidationTests(IsolatedParking, unittest.TestCase):
    def test_threshold_and_error_units(self):
        mae, rmse, brier, missed, alarms = v.scores([.8, .3], [.6, .5], [.25, .5])
        self.assertAlmostEqual(mae, .2)
        self.assertAlmostEqual(rmse, .2)
        self.assertAlmostEqual(brier, (.75**2+.5**2)/2)
        self.assertEqual((missed, alarms), (1, 1))

    def test_invalid_scores_rejected(self):
        for bad in ([], [float("nan")], [1.1], [-.2], [0, 1]):
            with self.assertRaises(ValueError):
                v.scores([1], [1], bad)

    def test_reference_predictions_match_runtime(self):
        # Compare scalar dashboard inference against independent batch calculations.
        cases = [(0, 0, 0), (2, .25, 13), (3, -.25, 13), (4, 1, 23.75)]
        weekday = datetime.now().weekday()
        rows = pd.DataFrame([dict(occ_rate_now=n/4, occ_change_30m=change, hour_of_day=h,
                                  day_of_week=weekday, is_weekend=int(weekday>=5))
                             for n, change, h in cases])
        for name, filename in v.FILES.items():
            model = v.load_model(v.ROOT / filename)
            expected, prob = v.predict(rows, {name: model})[name]
            with patch.object(p, "ai_bundle", model):
                for i, (n, change, hour) in enumerate(cases):
                    result = p.predict_ai_risk(n, hour, log_pred=False, history=(change, "READY", 1800))
                    self.assertAlmostEqual(result[2], expected[i]*4, delta=.005001)
                    self.assertAlmostEqual(result[3], prob[i]*100, delta=.050001)
        self.assertEqual(p.get_recent_ai_predictions(), [])

    def audit(self, source="simulation"):
        output = io.StringIO()
        with redirect_stdout(output):
            v.audit_db(p.DB_FILE, source)
        return output.getvalue()

    def test_no_creation_on_missing_path(self):
        missing = Path(p.DB_FILE).with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            v.audit_db(missing, "simulation")
        self.assertFalse(missing.exists())

    def test_evaluation_after_restart_and_demo_isolation(self):
        now = int(time.time())
        for age in [2400, 2100]:
            p.log_ai_prediction(1, 0, 13, 0, 62.5, 2.5, 75, "HIGH RISK", issued_at=now-age)
        p.history_feature(4, now-600, record=True)
        p.init_db()
        p.evaluate_due_predictions()
        metrics = p.forecast_metrics()
        before = self.audit()
        self.assertIn("1 matched, 1 missing", before)
        self.assertIn("MAE 1.500 bays | baseline MAE 3.000 bays | RMSE 1.500 bays | Brier 0.06250", before)
        self.assertEqual(metrics["mae_bays"], 1.5)
        self.assertIn("No accuracy estimate", self.audit("serial"))
        client = p.app.test_client()
        with client.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=time.time(), _csrf_token="demo-check")
        with patch.object(p, "_demo_run", None), patch.object(p, "ai_bundle", {"horizon_minutes":30}), \
                patch.object(p, "predict_ai_risk", return_value=("LOW", 50, 2, 5, "", "")):
            start = client.post("/api/admin/ai-demo", json={"action":"start", "scenario":"filling"},
                                headers={"X-CSRF-Token":"demo-check"})
            self.assertEqual(start.status_code, 200)
            p._demo_run["start"] -= 31
            self.assertEqual(client.get("/api/admin/ai-demo").get_json()["status"], "COMPLETE")
        self.assertEqual(before, self.audit())
        self.assertEqual(metrics, p.forecast_metrics())

    def test_out_of_window_match_rejected(self):
        p.log_ai_prediction(0, 0, 13, 0, 0, 0, 1, "LOW")
        with closing(p.get_conn()) as c:
            c.execute("""UPDATE ai_predictions SET evaluation_status='MATCHED',
                         actual_bays=0, actual_occ_pct=0, matched_epoch=target_epoch+31""")
            c.commit()
        with self.assertRaises(ValueError):
            self.audit()
