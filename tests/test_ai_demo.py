"""Phase 5D: isolated accelerated demonstration with a controlled clock."""
import copy
import time
import unittest
from unittest.mock import patch

import parking_system as p
from test_concurrency import IsolatedParking


class DemoTests(IsolatedParking, unittest.TestCase):
    url = "/api/admin/ai-demo"

    def setUp(self):
        super().setUp()
        self.client = p.app.test_client()
        with self.client.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=time.time(), _csrf_token="demo-test")
        self.enterContext(patch.object(p, "_demo_run", None))
        self.enterContext(patch.object(p, "ai_bundle", {"horizon_minutes": 30}))
        self.predict = self.enterContext(patch.object(p, "predict_ai_risk",
            return_value=("LOW RISK", 56.25, 2.25, 5.0, "", "")))
        self.clock = self.enterContext(patch.object(p.time, "monotonic", return_value=1000))

    def post(self, action="start", scenario="filling"):
        return self.client.post(self.url, json=dict(action=action, scenario=scenario),
                                headers={"X-CSRF-Token": "demo-test"})

    def at(self, elapsed):
        self.clock.return_value = 1000 + elapsed
        return self.client.get(self.url).get_json()

    def test_admin_only(self):
        guest = p.app.test_client()
        self.assertEqual(guest.get(self.url).status_code, 401)
        with guest.session_transaction() as s:
            s["_csrf_token"] = "test"
        self.assertEqual(guest.post(self.url, json={"action": "reset"},
                                    headers={"X-CSRF-Token": "test"}).status_code, 401)

    def test_csrf(self):
        self.assertEqual(self.client.post(self.url, json={"action": "start"}).status_code, 400)
        self.predict.assert_not_called()

    def test_idle_and_invalid_requests(self):
        self.assertEqual(self.at(0)["status"], "IDLE")
        self.assertEqual(self.post("unknown").status_code, 400)
        self.assertEqual(self.post(scenario=[]).status_code, 400)
        self.assertEqual(self.post("stop").status_code, 409)

    def test_inference_uses_history_only_and_no_logging(self):
        self.post()
        self.predict.assert_called_once_with(2, 13, log_pred=False, history=(.25, "READY", 1800))
        self.assertEqual(self.at(10)["observed"], 3)
        self.assertEqual(self.at(29.99)["status"], "RUNNING")
        self.assertIsNone(self.at(29.99)["error"])
        result = self.at(30)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["observed"], 4)
        self.assertEqual(result["error"], 1.75)
        self.assertEqual(self.at(90), result)
        self.assertEqual(self.predict.call_count, 1)

    def test_stop_freezes_and_reset_clears(self):
        self.post()
        self.at(12)
        stopped = self.post("stop").get_json()
        self.assertEqual(stopped["status"], "STOPPED")
        self.assertEqual(stopped, self.at(40))
        self.assertIsNone(stopped["error"])
        self.assertEqual(self.post("reset").get_json(), {"status": "IDLE", "elapsed": 0})

    def test_duplicate_start(self):
        self.post()
        self.assertEqual(self.post(scenario="clearing").status_code, 409)
        self.assertEqual(self.at(30)["scenario"], "filling")
        self.assertEqual(self.predict.call_count, 1)

    def test_scenarios(self):
        for scenario, end in [("steady", 2), ("clearing", 0), ("filling", 4)]:
            self.post("reset")
            self.clock.return_value = 1000
            self.assertEqual(self.post(scenario=scenario).status_code, 200)
            self.assertEqual(self.at(30)["observed"], end)

    def test_unavailable_and_invalid_forecasts(self):
        for bundle in [None, {"horizon_minutes": 60}]:
            with patch.object(p, "ai_bundle", bundle):
                self.assertEqual(self.post().status_code, 503)
        self.predict.return_value = ("AI ERROR", None, None, None, "", "")
        self.assertEqual(self.post().status_code, 503)
        self.assertEqual(self.at(10)["status"], "IDLE")

    def test_no_live_side_effects(self):
        state = copy.deepcopy(p.state)
        with patch.object(p, "get_conn", side_effect=AssertionError("DB accessed")):
            self.post()
            self.at(30)
            self.post("reset")
        self.assertEqual(state, p.state)
        self.mock_sync.assert_not_called()
        self.mock_send.assert_not_called()
