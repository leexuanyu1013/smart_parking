"""Exercise quick drivers against disposable databases and a simulated ESP32."""
from contextlib import closing
from pathlib import Path
import unittest
from unittest.mock import patch

import driver_accounts as accounts
import parking_system as p
import test_wifi_bridge as bridge
from test_concurrency import IsolatedParking


class QuickDemo(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.normal = p.DB_FILE
        self.enterContext(patch.object(p, "BASE_DIR", str(Path(self.normal).parent)))
        self.enterContext(patch.object(p, "QUICK_DEMO", False))
        self.enterContext(patch.object(p, "USE_WIFI", False))
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.phone = p.app.test_client()

    def enable(self):
        accounts.configure_demo(p)
        p.init_db()

    def post(self, path, **data):
        with self.phone.session_transaction() as session:
            token = session["_csrf_token"]
        return self.phone.post(path, data=dict(data, csrf_token=token))

    def select(self, vehicle="CAR001"):
        self.assertIn("QUICK DEMO", self.phone.get("/").text)
        response = self.post("/drivers/quick", vehicle=vehicle)
        self.assertEqual(response.status_code, 303)
        body = self.phone.get("/drivers").text
        self.assertIn(vehicle, body)
        self.assertNotIn("Get pairing code", body)

    def visits(self):
        return self.phone.get("/api/drivers/visits").json["visits"]

    def test_disabled_by_default(self):
        self.assertNotIn("/drivers/quick", self.phone.get("/").text)
        self.phone.get("/drivers")
        self.assertEqual(self.post("/drivers/quick", vehicle="CAR001").status_code, 404)

    def test_isolation_and_restart(self):
        self.insert_session(vehicle="CAR004")
        self.enable()
        self.assertEqual(Path(p.DB_FILE).name, "parking_demo.db")
        self.select("CAR004")
        self.assertFalse(self.visits())
        self.insert_session(vehicle="CAR004", bay=4)
        p.init_db()
        self.assertEqual(self.visits()[0]["bay_number"], 4)
        with patch.object(p, "DB_FILE", self.normal), patch.object(p, "QUICK_DEMO", False):
            self.assertEqual(self.phone.get("/api/drivers/visits").status_code, 401)
            self.assertEqual(self.row(1)["bay_number"], 1)

    def test_cannot_adopt_existing_data(self):
        self.insert_session()
        with closing(p.get_conn()) as db, self.assertRaises(RuntimeError):
            accounts.seed_demo(db)

    def test_four_links_and_switch(self):
        self.enable()
        for i, vehicle in enumerate(accounts.VEHICLES, 1):
            self.insert_session(vehicle, i)
        for i, vehicle in enumerate(accounts.VEHICLES, 1):
            self.select(vehicle)
            self.assertEqual([r["bay_number"] for r in self.visits()], [i])
        self.post("/drivers/logout")
        self.assertEqual(self.phone.get("/api/drivers/visits").status_code, 401)

    def test_no_admin_or_link_changes(self):
        self.enable()
        with self.phone.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=p._admin_session_now())
        self.assertIn("QUICK DEMO", self.phone.get("/admin").text)
        self.assertEqual(self.phone.get("/admin/drivers").status_code, 404)
        self.select()
        self.assertNotEqual(self.phone.get("/admin").status_code, 200)
        for path in ("/drivers/auth", "/drivers/request"):
            self.assertEqual(self.post(path).status_code, 404)

    def test_invalid_input(self):
        self.enable()
        self.phone.get("/")
        self.assertEqual(self.phone.post("/drivers/quick", data={"vehicle":"CAR001"}).status_code, 400)
        self.assertEqual(self.post("/drivers/quick", vehicle="admin").status_code, 400)

    def test_simulation_checkout(self):
        self.enable()
        sid = self.prepare_checkout()
        self.select("CAR002")
        self.assertEqual(self.post("/api/drivers/pay", session_id=sid).status_code, 409)
        self.select()
        self.assertEqual(self.post("/api/drivers/pay", session_id=sid).status_code, 200)
        self.assertTrue(p.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.visits()[0]["session_status"], "COMPLETED")

    def test_wifi_checkout(self):
        p.USE_WIFI = p.USE_SERIAL = True
        self.enable()
        self.assertEqual(Path(p.DB_FILE).name, "parking_demo_hardware.db")
        p.state.update(last_sensor_at=None, hw_synced=False, prev_ir1=None, prev_ir2=None)
        device = bridge.Bridge()
        device.dev = bridge.w.device_app(p, bridge.KEY).test_client()
        device.web = p.app.test_client()
        with device.web.session_transaction() as s:
            s.update(is_admin=True, admin_authenticated_at=p._admin_session_now(), _csrf_token="test")
        self.select()
        sid = device.parked()
        self.assertEqual(self.visits()[0]["session_id"], sid)
        self.assertEqual(device.post(bridge.EXIT), "")
        self.assertEqual(self.post("/api/drivers/pay", session_id=sid).status_code, 200)
        self.assertEqual(device.post(bridge.EXIT), "PAY:OK")
        device.post("P:0,1,0,0,0,0,4,0,1")
        device.post(bridge.EMPTY)
        self.assertEqual(self.visits()[0]["session_status"], "COMPLETED")
