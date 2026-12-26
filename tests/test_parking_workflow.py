import copy
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import parking_system as parking


class ParkingWorkflowTests(unittest.TestCase):

    def setUp(self):
        # Keep the user's real database and runtime state untouched.
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_file = parking.DB_FILE
        self.original_state = parking.state
        self.original_use_serial = parking.USE_SERIAL
        self.original_demo_time_scale = parking.DEMO_TIME_SCALE

        parking.DB_FILE = os.path.join(self.temp_dir.name, "test_parking.db")
        parking.state = copy.deepcopy(self.original_state)
        parking.USE_SERIAL = False
        parking.DEMO_TIME_SCALE = True

        # Reset transaction-related runtime state.
        parking.state["bays"] = [0, 0, 0, 0]
        parking.state["pending_exit"] = None
        parking.state["exit_authorized"] = None
        parking.state["payment_in_progress"] = False
        parking.state["exit_in_progress"] = False
        parking.state["gate_out"] = 0

        parking.init_db()

        # Prevent tests from sending commands to real hardware or Blynk.
        self.send_patch = patch.object(parking, "send_to_esp32")
        self.sync_patch = patch.object(parking, "sync_all_to_blynk")

        self.mock_send = self.send_patch.start()
        self.mock_sync = self.sync_patch.start()

        self.addCleanup(self.send_patch.stop)
        self.addCleanup(self.sync_patch.stop)
        self.addCleanup(self.restore_environment)

    def restore_environment(self):
        parking.DB_FILE = self.original_db_file
        parking.state = self.original_state
        parking.USE_SERIAL = self.original_use_serial
        parking.DEMO_TIME_SCALE = self.original_demo_time_scale
        self.temp_dir.cleanup()

    def insert_active_session(self, vehicle_id="CAR100", bay_number=2):
        """Insert an ACTIVE session directly into the temporary database."""
        entry_time = (
            datetime.now() - timedelta(minutes=30)
        ).strftime("%Y-%m-%d %H:%M:%S")

        conn = parking.get_conn()
        try:
            cursor = conn.execute(
                """
                INSERT INTO parking_sessions (
                    vehicle_id,
                    bay_number,
                    entry_time,
                    payment_status,
                    session_status
                )
                VALUES (?, ?, ?, 'UNPAID', 'ACTIVE')
                """,
                (vehicle_id, bay_number, entry_time),
            )
            conn.commit()
            return cursor.lastrowid
        finally:
            conn.close()

    def get_session(self, session_id):
        conn = parking.get_conn()
        try:
            return conn.execute(
                """
                SELECT *
                FROM parking_sessions
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
        finally:
            conn.close()

    def test_complete_parking_transaction(self):
        """Test ACTIVE -> PAYMENT_PENDING -> EXIT_AUTHORIZED -> COMPLETED."""
        session_id = self.insert_active_session("CAR100", 2)
        parking.state["bays"] = [0, 1, 0, 0]

        # Step 1: Prepare exit and calculate the parking fee.
        result = parking.prepare_exit("CAR100")

        self.assertTrue(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "PAYMENT_PENDING")
        self.assertEqual(row["payment_status"], "UNPAID")
        self.assertIsNotNone(row["billing_time"])
        self.assertGreater(row["parking_fee"], 0)

        self.assertIsNotNone(parking.state["pending_exit"])
        self.assertEqual(
            parking.state["pending_exit"]["session_id"],
            session_id,
        )

        # Step 2: Complete payment.
        result = parking.complete_payment(
            expected_session_id=session_id
        )

        self.assertTrue(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "EXIT_AUTHORIZED")
        self.assertEqual(row["payment_status"], "PAID")
        self.assertIsNotNone(row["payment_time"])

        self.assertIsNone(parking.state["pending_exit"])
        self.assertIsNotNone(parking.state["exit_authorized"])
        self.assertEqual(parking.state["gate_out"], 1)

        # Step 3: Finalize the exit.
        result = parking.finalize_exit(
            expected_session_id=session_id
        )

        self.assertTrue(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "COMPLETED")
        self.assertEqual(row["payment_status"], "PAID")
        self.assertEqual(row["bay_number"], 2)
        self.assertIsNotNone(row["exit_time"])

        self.assertIsNone(parking.state["exit_authorized"])
        self.assertEqual(parking.state["gate_out"], 0)
        self.assertEqual(parking.state["bays"], [0, 0, 0, 0])

        # Confirm external hardware/service calls were mocked.
        self.assertTrue(self.mock_send.called)
        self.assertTrue(self.mock_sync.called)

    def test_payment_rejected_without_pending_exit(self):
        result = parking.complete_payment()

        self.assertFalse(result)
        self.assertIsNone(parking.state["exit_authorized"])

    def test_payment_rejected_for_wrong_session_id(self):
        session_id = self.insert_active_session("CAR101", 1)
        parking.state["bays"] = [1, 0, 0, 0]

        self.assertTrue(parking.prepare_exit("CAR101"))

        result = parking.complete_payment(
            expected_session_id=session_id + 999
        )

        self.assertFalse(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "PAYMENT_PENDING")
        self.assertEqual(row["payment_status"], "UNPAID")
        self.assertIsNotNone(parking.state["pending_exit"])

    def test_exit_rejected_without_authorization(self):
        session_id = self.insert_active_session("CAR102", 3)

        result = parking.finalize_exit(
            expected_session_id=session_id
        )

        self.assertFalse(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "ACTIVE")

    def test_prepare_exit_rejected_for_unknown_vehicle(self):
        result = parking.prepare_exit("UNKNOWN_CAR")

        self.assertFalse(result)
        self.assertIsNone(parking.state["pending_exit"])

    def test_prepare_exit_rejected_when_bay_is_unassigned(self):
        session_id = self.insert_active_session(
            vehicle_id="CAR103",
            bay_number=None,
        )

        result = parking.prepare_exit("CAR103")

        self.assertFalse(result)

        row = self.get_session(session_id)
        self.assertEqual(row["session_status"], "ACTIVE")
        self.assertIsNone(parking.state["pending_exit"])


if __name__ == "__main__":
    unittest.main()