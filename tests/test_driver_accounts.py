"""Registered driver access and guest separation using isolated databases."""
from contextlib import closing
import unittest
from unittest.mock import patch
import parking_system as p
from test_concurrency import IsolatedParking
import test_wifi_bridge as bridge


class Accounts(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.admin, self.driver, self.other = [p.app.test_client() for _ in range(3)]
        for client in (self.admin, self.driver, self.other):
            with client.session_transaction() as s:
                s["_csrf_token"] = "test"
                if client is self.admin:
                    s.update(is_admin=True, admin_authenticated_at=p._admin_session_now())
        self.assertEqual(self.auth().status_code, 303)

    def post(self, client, path, **values):
        return client.post(path, data=dict(csrf_token="test", **values))

    def auth(self, action="register", password="example-only-123", client=None, name="alice"):
        return self.post(client or self.driver, "/drivers/auth", username=name, password=password, action=action)

    def request(self):
        self.post(self.driver, "/drivers/request", vehicle="CAR001")
        with closing(p.get_conn()) as db:
            return db.execute("SELECT pair_code FROM drivers WHERE username='alice'").fetchone()[0]

    def approve(self, code=None):
        return self.post(self.admin, "/admin/drivers", vehicle="CAR001", code=code or self.request(),
                         username="alice", verified=1, action="approve")

    def revoke(self):
        return self.post(self.admin, "/admin/drivers", vehicle="CAR001", link=1, verified=1, action="revoke")

    def visits(self, client=None):
        return (client or self.driver).get("/api/drivers/visits").json["visits"]

    def pay(self, sid, client=None):
        return self.post(client or self.driver, "/api/drivers/pay", session_id=sid)

    def test_identity(self):
        self.assertEqual(self.auth().status_code, 409)
        self.post(self.driver, "/drivers/logout")
        self.assertEqual(self.driver.get("/api/drivers/visits").status_code, 401)
        self.assertEqual(self.auth("login", "invalid_password").status_code, 403)
        self.assertEqual(self.auth("login").status_code, 303)
        self.assertIn("alice", self.driver.get("/drivers").text)

    def test_approval(self):
        code = self.request()
        self.assertNotEqual(self.driver.get("/admin/drivers").status_code, 200)
        self.assertEqual(self.driver.post("/drivers/request", data={"vehicle":"CAR001"}).status_code, 400)
        self.assertEqual(self.approve("wrong").status_code, 409)
        self.assertEqual(self.approve(code).status_code, 303)
        self.assertEqual(self.approve(code).status_code, 409)
        self.assertIn("alice", self.admin.get("/admin/drivers").text)

    def test_expired_code(self):
        code = self.request()
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE drivers SET deadline=0")
        self.assertEqual(self.approve(code).status_code, 409)

    def test_existing_guest(self):
        sid = self.insert_session()
        self.assertEqual(self.approve().status_code, 409)
        self.assertFalse(self.visits())
        self.assertEqual(self.post(self.admin, f"/api/admin/pass/{sid}/reveal").status_code, 200)

    def test_checkout(self):
        self.approve()
        sid = self.prepare_checkout()
        self.assertEqual(self.revoke().status_code, 409)
        self.assertEqual(self.post(self.admin, f"/api/admin/pass/{sid}/reveal").status_code, 409)
        self.auth(client=self.other, name="bob")
        self.assertFalse(self.visits(self.other))
        self.assertEqual(self.pay(sid, self.other).status_code, 409)
        self.assertEqual(self.row(sid)["payment_status"], "UNPAID")
        self.assertEqual(self.pay(sid).status_code, 200)
        self.assertEqual(self.pay(sid).status_code, 409)
        self.assertTrue(p.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.visits()[0]["session_status"], "COMPLETED")

    def test_history_boundaries(self):
        self.insert_session(status="COMPLETED")
        self.approve()
        sid = self.insert_session()
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE parking_sessions SET session_status='COMPLETED' WHERE session_id=?", (sid,))
        self.assertEqual(self.revoke().status_code, 303)
        self.insert_session()
        p.init_db()
        self.assertEqual([v["session_id"] for v in self.visits()], [sid])

    def test_wifi_entry(self):
        self.approve()
        self.enterContext(patch.object(p, "USE_WIFI", True))
        p.USE_SERIAL = True
        p.state.update(last_sensor_at=None, hw_synced=False, prev_ir1=None, prev_ir2=None)
        device = bridge.Bridge()
        device.dev = bridge.w.device_app(p, bridge.KEY).test_client()
        device.web = self.admin
        device.entry()
        self.assertEqual(self.visits()[0]["vehicle_id"], "CAR001")
        self.assertIsNone(self.visits()[0]["bay_number"])

    def test_registration_password_limits(self):
        for size, expected in [(3, 400), (4, 303), (20, 303), (21, 400)]:
            with self.subTest(size=size):
                name = f"user{size}"
                password = "a" * size
                self.assertEqual(self.auth(password=password, name=name).status_code, expected)
                if expected == 303:
                    self.post(self.driver, "/drivers/logout")
                    self.assertEqual(self.auth("login", password, name=name).status_code, 303)

    def test_legacy_long_password_login(self):
        from werkzeug.security import generate_password_hash
        password = "x" * 128
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE drivers SET password_hash=? WHERE username='alice'",
                       (generate_password_hash(password),))
        self.post(self.driver, "/drivers/logout")
        self.assertEqual(self.auth("login", password).status_code, 303)
