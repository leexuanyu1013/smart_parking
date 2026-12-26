import os
import sqlite3
import tempfile
import unittest

import parking_system as parking


class ParkingBaselineTests(unittest.TestCase):

    def setUp(self):
        # Use a separate temporary database for every test.
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_file = parking.DB_FILE
        parking.DB_FILE = os.path.join(
            self.temp_dir.name,
            "test_parking.db"
        )

        parking.init_db()

    def tearDown(self):
        # Restore the original database path.
        parking.DB_FILE = self.original_db_file
        self.temp_dir.cleanup()

    def insert_session(
        self,
        vehicle_id,
        bay_number,
        session_status="ACTIVE",
        payment_status="UNPAID",
        entry_time="2026-12-26 10:00:00"
    ):
        conn = parking.get_conn()

        try:
            cursor = conn.execute(
                """
                INSERT INTO parking_sessions
                (
                    vehicle_id,
                    bay_number,
                    entry_time,
                    payment_status,
                    session_status
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    vehicle_id,
                    bay_number,
                    entry_time,
                    payment_status,
                    session_status
                )
            )
            conn.commit()
            return cursor.lastrowid
        finally:
            conn.close()

    # --------------------------------------------------
    # 1. Input parsing tests
    # --------------------------------------------------

    def test_parse_optional_int_valid_number(self):
        self.assertEqual(parking.parse_optional_int("25"), 25)

    def test_parse_optional_int_integer_input(self):
        self.assertEqual(parking.parse_optional_int(10), 10)

    def test_parse_optional_int_empty_input(self):
        self.assertIsNone(parking.parse_optional_int(""))

    def test_parse_optional_int_whitespace(self):
        self.assertIsNone(parking.parse_optional_int("   "))

    def test_parse_optional_int_none(self):
        self.assertIsNone(parking.parse_optional_int(None))

    def test_parse_optional_int_invalid_input(self):
        self.assertIsNone(parking.parse_optional_int("ABC"))

    # --------------------------------------------------
    # 2. Database initialization tests
    # --------------------------------------------------

    def test_database_tables_created(self):
        conn = parking.get_conn()

        try:
            tables = {
                row["name"]
                for row in conn.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table'
                    """
                ).fetchall()
            }

            self.assertIn("parking_sessions", tables)
            self.assertIn("ai_predictions", tables)
        finally:
            conn.close()

    def test_parking_sessions_required_columns_exist(self):
        conn = parking.get_conn()

        try:
            columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(parking_sessions)"
                ).fetchall()
            }

            required_columns = {
                "session_id",
                "vehicle_id",
                "bay_number",
                "entry_time",
                "billing_time",
                "payment_time",
                "exit_time",
                "cancelled_at",
                "payment_status",
                "session_status"
            }

            self.assertTrue(required_columns.issubset(columns))
        finally:
            conn.close()

    # --------------------------------------------------
    # 3. Parking session lookup tests
    # --------------------------------------------------

    def test_has_open_session_returns_true(self):
        self.insert_session("CAR001", 1)

        conn = parking.get_conn()

        try:
            result = parking.has_open_session(conn, "CAR001")
            self.assertTrue(result)
        finally:
            conn.close()

    def test_has_open_session_returns_false_for_unknown_vehicle(self):
        conn = parking.get_conn()

        try:
            result = parking.has_open_session(conn, "UNKNOWN")
            self.assertFalse(result)
        finally:
            conn.close()

    def test_completed_session_is_not_open(self):
        self.insert_session(
            "CAR002",
            2,
            session_status="COMPLETED",
            payment_status="PAID"
        )

        conn = parking.get_conn()

        try:
            result = parking.has_open_session(conn, "CAR002")
            self.assertFalse(result)
        finally:
            conn.close()

    # --------------------------------------------------
    # 4. Session listing tests
    # --------------------------------------------------

    def test_get_sessions_returns_inserted_session(self):
        self.insert_session("CAR003", 3)

        sessions = parking.get_sessions()

        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["vehicle_id"], "CAR003")
        self.assertEqual(sessions[0]["bay_number"], 3)

    def test_get_sessions_adds_entry_timestamp(self):
        self.insert_session("CAR004", 4)

        sessions = parking.get_sessions()

        self.assertIn("entry_ms", sessions[0])
        self.assertGreater(sessions[0]["entry_ms"], 0)

    # --------------------------------------------------
    # 5. Database uniqueness tests
    # --------------------------------------------------

    def test_duplicate_open_vehicle_is_rejected(self):
        self.insert_session("CAR005", 1)

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_session("CAR005", 2)

    def test_duplicate_open_bay_is_rejected(self):
        self.insert_session("CAR006", 1)

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_session("CAR007", 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)