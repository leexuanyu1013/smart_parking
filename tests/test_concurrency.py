"""Payment concurrency regression tests; no real database or hardware."""
import copy
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import call, patch

import parking_system as parking


class IsolatedParking:
    """Shared test fixture; no runtime workers or real external I/O."""

    def setUp(self):
        super().setUp()
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(parking, "DB_FILE", os.path.join(temp_dir, "test.db")))
        self.enterContext(patch.object(parking, "state", copy.deepcopy(parking.state)))
        self.enterContext(patch.object(parking, "USE_SERIAL", False))
        self.enterContext(patch.object(parking, "DEMO_TIME_SCALE", True))
        parking.state.update(
            bays=[0, 0, 0, 0], pending_entry=None, pending_exit=None,
            exit_authorized=None, payment_in_progress=False, exit_in_progress=False,
            gate_in=0, gate_out=0, hw_synced=True, entry_scan_requested=False,
            exit_scan_requested=False,
        )
        self.mock_send = self.enterContext(patch.object(parking, "send_to_esp32"))
        self.mock_sync = self.enterContext(patch.object(parking, "sync_all_to_blynk"))
        parking.init_db()

    def insert_session(self, vehicle="CAR001", bay=1, status="ACTIVE", payment="UNPAID"):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = parking.get_conn()
        try:
            cursor = conn.execute(
                """INSERT INTO parking_sessions
                   (vehicle_id, bay_number, entry_time, billing_time, payment_time,
                    duration_minutes, parking_fee, payment_status, session_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (vehicle, bay, now, now if status != "ACTIVE" else None,
                 now if payment == "PAID" else None, 60.0, 2.0, payment, status),
            )
            conn.commit()
            return cursor.lastrowid
        finally:
            conn.close()

    def row(self, sid):
        conn = parking.get_conn()
        try:
            return conn.execute("SELECT * FROM parking_sessions WHERE session_id=?", (sid,)).fetchone()
        finally:
            conn.close()

    def prepare_checkout(self):
        sid = self.insert_session()
        parking.state["bays"][0] = 1
        self.assertTrue(parking.prepare_exit("CAR001"))
        self.mock_send.reset_mock()
        self.mock_sync.reset_mock()
        return sid


class PaymentConcurrencyTests(IsolatedParking, unittest.TestCase):
    def test_competing_driver_and_admin_confirmations_only_one_succeeds(self):
        sid = self.prepare_checkout()
        barrier = threading.Barrier(2)

        def confirm(source):
            barrier.wait(timeout=5)
            return parking.complete_payment(source=source, expected_session_id=sid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            driver = pool.submit(confirm, "Driver Portal")
            admin = pool.submit(confirm, "Flask Admin")
            results = [driver.result(timeout=10), admin.result(timeout=10)]

        self.assertCountEqual(results, [True, False])
        self.assertEqual(self.row(sid)["payment_status"], "PAID")
        self.assertEqual(self.row(sid)["session_status"], "EXIT_AUTHORIZED")
        self.assertIsNotNone(self.row(sid)["payment_time"])
        self.assertIsNone(parking.state["pending_exit"])
        self.assertEqual(parking.state["exit_authorized"]["session_id"], sid)
        self.assertFalse(parking.state["payment_in_progress"])
        self.assertEqual(parking.state["bays"], [1, 0, 0, 0])
        self.assertEqual(self.mock_send.call_args_list, [call("PAY:OK"), call("C:OUT_OK,CAR001")])
        self.mock_sync.assert_called_once_with(extra_updates={"V11": 0})

    def test_repeated_confirmation_does_not_replace_payment_time_or_resend(self):
        sid = self.prepare_checkout()
        self.assertTrue(parking.complete_payment(expected_session_id=sid))
        paid_at = self.row(sid)["payment_time"]
        self.mock_send.reset_mock()
        self.mock_sync.reset_mock()
        self.assertFalse(parking.complete_payment(expected_session_id=sid))
        self.assertEqual(self.row(sid)["payment_time"], paid_at)
        self.mock_send.assert_not_called()
        self.mock_sync.assert_not_called()
