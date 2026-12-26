"""Recovery from persisted sessions without starting runtime services."""
import unittest
from unittest.mock import patch

import parking_system as parking
from test_concurrency import IsolatedParking


class RecoveryTests(IsolatedParking, unittest.TestCase):
    def test_assigned_active_session_restores_occupied_bay(self):
        self.insert_session(bay=3)
        parking.restore_runtime_state()
        self.assertEqual(parking.state["bays"], [0, 0, 1, 0])
        self.assertIsNone(parking.state["pending_exit"])

    def test_unassigned_entry_restores_manual_assignment_and_full_baseline(self):
        sid = self.insert_session(bay=None)
        self.insert_session(vehicle="CAR002", bay=4)
        parking.restore_runtime_state()
        pending = parking.state["pending_entry"]
        self.assertEqual(pending["session_id"], sid)
        self.assertTrue(pending["ambiguous"])
        self.assertFalse(pending["assigning"])
        self.assertEqual(pending["baseline_bays"], [0, 0, 0, 1])

    def test_pending_payment_restores_fee_and_duration(self):
        sid = self.insert_session(bay=2, status="PAYMENT_PENDING")
        parking.restore_runtime_state()
        pending = parking.state["pending_exit"]
        self.assertEqual(pending["session_id"], sid)
        self.assertEqual(pending["fee"], 2.0)
        self.assertEqual(pending["duration_str"], "01:00")
        self.assertEqual(parking.state["bays"], [0, 1, 0, 0])
        self.assertIsNone(parking.state["exit_authorized"])

    def test_paid_session_restores_simulated_gate_and_keeps_bay_occupied(self):
        sid = self.insert_session(bay=2, status="EXIT_AUTHORIZED", payment="PAID")
        parking.restore_runtime_state()
        self.assertEqual(parking.state["exit_authorized"]["session_id"], sid)
        self.assertEqual(parking.state["gate_out"], 1)
        self.assertEqual(parking.state["bays"], [0, 1, 0, 0])
        self.mock_send.assert_not_called()
        self.assertTrue(parking.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.row(sid)["session_status"], "COMPLETED")
        self.assertEqual(parking.state["bays"], [0, 0, 0, 0])

    def test_hardware_recovery_requires_ack_and_does_not_send_commands(self):
        sid = self.insert_session(status="EXIT_AUTHORIZED", payment="PAID")
        with patch.object(parking, "USE_SERIAL", True):
            parking.restore_runtime_state()
            authorized = parking.state["exit_authorized"]
            self.assertEqual(authorized["session_id"], sid)
            self.assertFalse(authorized["gate_cmd_accepted"])
            self.assertFalse(parking.state["hw_synced"])
            self.assertEqual(parking.state["gate_out"], 0)
            self.mock_send.assert_not_called()
            self.mock_sync.assert_not_called()

    def test_completed_and_cancelled_sessions_do_not_occupy_bays(self):
        self.insert_session(status="COMPLETED", payment="PAID")
        self.insert_session(vehicle="CAR002", bay=None, status="CANCELLED")
        parking.restore_runtime_state()
        self.assertEqual(parking.state["bays"], [0, 0, 0, 0])
        for key in ("pending_entry", "pending_exit", "exit_authorized"):
            self.assertIsNone(parking.state[key])
