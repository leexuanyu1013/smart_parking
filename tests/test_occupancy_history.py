"""Timestamped AI features, isolated from the production database and services."""
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
import parking_system as p
from test_concurrency import IsolatedParking


class OccupancyHistoryTests(IsolatedParking, unittest.TestCase):
    now = 2000000

    def sample(self, count, age):
        return p.history_feature(count, self.now - age, record=True)

    def rows(self):
        conn = p.get_conn()
        try:
            return conn.execute("SELECT * FROM occupancy_history").fetchall()
        finally:
            conn.close()

    def test_warming_up_ignores_short_bursts(self):
        self.sample(0, 1199)
        self.assertEqual(p.history_feature(4, self.now), (0, "WARMING UP", None))

    def test_estimated_scales_elapsed_minutes(self):
        self.sample(1, 1200)
        self.assertEqual(p.history_feature(2, self.now), (.375, "ESTIMATED", 1200))

    def test_ready_uses_nearest_observation(self):
        self.sample(0, 1820)
        self.sample(3, 1800)
        self.sample(1, 1500)
        self.assertEqual(p.history_feature(2, self.now), (-.25, "READY", 1800))

    def test_tolerance_boundaries(self):
        for age, label in [(1831, "WARMING UP"), (1830, "READY"), (1770, "READY")]:
            self.sample(2, age)
            self.assertEqual(p.history_feature(2, self.now)[1], label)

    def test_future_and_stale_rows_ignored(self):
        self.sample(4, 3600)
        self.sample(0, -10)
        self.assertEqual(p.history_feature(2, self.now)[1], "WARMING UP")

    def test_simulation_and_serial_do_not_mix(self):
        self.sample(4, 1800)
        with patch.object(p, "USE_SERIAL", True):
            self.assertEqual(p.history_feature(2, self.now)[1], "WARMING UP")
            self.sample(0, 1800)
            self.assertEqual(p.history_feature(2, self.now)[0], .5)
        self.assertEqual(p.history_feature(2, self.now)[0], -.5)

    def test_retention_and_duplicate_samples(self):
        self.sample(1, p.HISTORY_RETENTION + 1)
        self.sample(2, 0)
        self.sample(2, 0)
        self.assertEqual(len(self.rows()), 1)

    def test_legacy_four_column_table_preserved_across_restarts(self):
        sid = self.insert_session()
        self.addCleanup(setattr, p, "_history_table", p._history_table)
        conn = p.get_conn()
        try:
            conn.execute("DROP TABLE occupancy_history")
            conn.execute("CREATE TABLE occupancy_history (id INTEGER, stamp TEXT, used INTEGER, free INTEGER)")
            conn.execute("INSERT INTO occupancy_history VALUES (1, 'original', 3, 1)")
            conn.commit()
        finally:
            conn.close()
        p.init_db()
        self.assertEqual(self.sample(1, 1800)[1], "WARMING UP")
        p.init_db()
        self.assertEqual(self.sample(2, 0), (.25, "READY", 1800))
        self.assertEqual([tuple(r) for r in self.rows()], [(1, "original", 3, 1)])
        self.assertEqual(self.row(sid)["vehicle_id"], "CAR001")

    def test_existing_database_upgrade_and_restart(self):
        sid = self.insert_session()
        conn = p.get_conn()
        try:
            conn.execute("DROP TABLE occupancy_history")
            conn.commit()
        finally:
            conn.close()
        p.init_db()
        self.sample(1, 1800)
        p.init_db()
        self.assertEqual(self.row(sid)["vehicle_id"], "CAR001")
        self.assertEqual(p.history_feature(2, self.now)[1], "READY")

    def test_collects_without_model(self):
        with patch.object(p, "ai_bundle", None):
            p.refresh_forecast()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(p.state["ai_history_status"], "WARMING UP")

    def test_stale_serial_not_recorded(self):
        with patch.object(p, "USE_SERIAL", True):
            p.state.update(hw_synced=True, last_sensor_at=time.monotonic()-10)
            p.refresh_forecast()
            self.assertEqual(self.rows(), [])
            self.assertEqual(p.state["ai_history_status"], "UNAVAILABLE")
            p.state["last_sensor_at"] = time.monotonic()
            p.refresh_forecast()
            self.assertEqual(self.rows()[0]["source"], "serial")

    def test_storage_error_reports_unavailable(self):
        with patch.object(p, "get_conn", side_effect=sqlite3.OperationalError), self.assertLogs(p.app.logger):
            self.assertEqual(p.history_feature(1, self.now), (0, "UNAVAILABLE", None))

    def test_both_estimators_receive_clipped_feature(self):
        reg, cls = Mock(), Mock()
        reg.predict.return_value = [0]
        cls.predict_proba.return_value = np.array([[.9, .1]])
        bundle = dict(regressor=reg, classifier=cls, change_bounds=[-.06, .169])
        self.sample(1, 1800)
        with patch.object(p, "ai_bundle", bundle):
            result = p.predict_ai_risk(2, 12, False, history=p.history_feature(2, self.now))
        self.assertEqual(result[1], 50)
        x = reg.predict.call_args.args[0]
        np.testing.assert_array_equal(x, cls.predict_proba.call_args.args[0])
        np.testing.assert_allclose(x[0, :3], [.50, .169, 12])
        self.assertIn("raw=+0.250", result[4])

    def test_status_is_read_only(self):
        client = p.app.test_client()
        self.assertEqual(client.get("/api/status").json["ai_history_status"], "WARMING UP")
        self.assertEqual(self.rows(), [])
