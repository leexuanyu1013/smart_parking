"""Phase 3D.1 admin authentication tests with deterministic clocks."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import parking_system as parking
from test_concurrency import IsolatedParking


class AdminAuthenticationTests(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(parking.app.config, {
            "TESTING": True, "SESSION_COOKIE_SECURE": False,
        }))
        self.enterContext(patch.object(parking, "ADMIN_PASSWORD", "test-only-admin-password"))
        self.enterContext(patch.object(parking, "_admin_login_failures", {}))
        self.login_clock = 1000.0
        self.session_clock = 1000000.0
        self.enterContext(patch.object(parking, "_admin_login_now", side_effect=lambda: self.login_clock))
        self.enterContext(patch.object(parking, "_admin_session_now", side_effect=lambda: self.session_clock))
        self.client = parking.app.test_client()

    def token(self, client=None):
        client = client if client is not None else self.client
        with client.session_transaction() as session:
            return session["_csrf_token"]

    def login(self, password="test-only-admin-password", client=None, address="127.0.0.1", headers=None):
        client = client if client is not None else self.client
        env = {"REMOTE_ADDR": address}
        client.get("/admin/login", environ_overrides=env)
        return client.post("/admin/login", data={
            "password": password, "csrf_token": self.token(client),
        }, environ_overrides=env, headers=headers or {})

    def assert_not_admin(self, client=None):
        client = client if client is not None else self.client
        with client.session_transaction() as session:
            self.assertFalse(session.get("is_admin"))

    def test_correct_password_sets_absolute_timestamp_and_rotates_csrf(self):
        self.client.get("/admin/login")
        previous = self.token()
        result = self.login()
        self.assertEqual(result.status_code, 302)
        self.assertIn("/admin", result.location)
        self.assertIn("no-store", result.headers["Cache-Control"])
        with self.client.session_transaction() as session:
            self.assertTrue(session["is_admin"])
            self.assertEqual(session["admin_authenticated_at"], self.session_clock)
            self.assertNotEqual(session["_csrf_token"], previous)
        self.assertEqual(self.client.get("/admin").status_code, 200)

    def test_incorrect_password_gets_401_and_no_admin_session(self):
        response = self.login("wrong")
        self.assertEqual(response.status_code, 401)
        self.assertIn(b"Incorrect password", response.data)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assert_not_admin()

    def test_fifth_failure_blocks_even_correct_password_until_cooldown(self):
        for _ in range(4):
            self.assertEqual(self.login("wrong").status_code, 401)
        response = self.login("wrong")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "300")
        self.assertIn(b"Too many login attempts", response.data)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.login().status_code, 429)
        self.assert_not_admin()
        self.login_clock += 299
        self.assertEqual(self.login().headers["Retry-After"], "1")
        self.login_clock += 1
        self.assertEqual(self.login().status_code, 302)

    def test_failure_threshold_is_shared_across_browser_sessions(self):
        for _ in range(5):
            r = self.login("wrong", client=parking.app.test_client())
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.login().status_code, 429)

    def test_separate_client_address_not_blocked(self):
        for _ in range(5):
            self.login("wrong")
        self.assertEqual(self.login(client=parking.app.test_client(), address="192.0.2.12").status_code, 302)

    def test_raw_forwarded_header_does_not_bypass_direct_connection_limit(self):
        for n in range(5):
            result = self.login("wrong", headers={"X-Forwarded-For": f"192.0.2.{n+1}"})
        self.assertEqual(result.status_code, 429)
        self.assertEqual(self.login(headers={"X-Forwarded-For": "192.0.2.99"}).status_code, 429)

    def test_success_resets_failure_count(self):
        for _ in range(4):
            self.assertEqual(self.login("wrong").status_code, 401)
        self.assertEqual(self.login().status_code, 302)
        self.client.post("/admin/logout", data={"csrf_token": self.token()})
        self.assertEqual(self.login("wrong").status_code, 401)
        self.assertEqual(parking._admin_login_failures["127.0.0.1"][0], 1)

    def test_old_failures_expire(self):
        for _ in range(4):
            self.login("wrong")
        self.login_clock += parking.ADMIN_LOGIN_WINDOW_SEC
        self.assertEqual(self.login("wrong").status_code, 401)
        self.assertEqual(parking._admin_login_failures["127.0.0.1"][0], 1)

    def test_csrf_failure_does_not_count_as_password_attempt(self):
        self.client.get("/admin/login")
        for _ in range(6):
            self.assertEqual(self.client.post("/admin/login", data={
                "password": "wrong", "csrf_token": "invalid",
            }).status_code, 400)
        self.assertFalse(parking._admin_login_failures)
        self.assertEqual(self.login().status_code, 302)

    def test_unconfigured_password_fails_closed(self):
        with patch.object(parking, "ADMIN_PASSWORD", ""):
            response = self.login()
            self.assertEqual(response.status_code, 503)
            self.assertIn(b"temporarily unavailable", response.data)
            self.assert_not_admin()
            self.assertFalse(parking._admin_login_failures)

    def test_bounded_table_does_not_evict_active_failures(self):
        with patch.object(parking, "ADMIN_LOGIN_MAX_CLIENTS", 2):
            for address in ("192.0.2.1", "192.0.2.2"):
                self.login("wrong", client=parking.app.test_client(), address=address)
            response = self.login("wrong", address="192.0.2.3")
            self.assertEqual(response.status_code, 429)
            self.assertEqual(len(parking._admin_login_failures), 2)
            self.login_clock += parking.ADMIN_LOGIN_WINDOW_SEC
            self.assertEqual(self.login(address="192.0.2.3").status_code, 302)
            self.assertFalse(parking._admin_login_failures)

    def test_concurrent_attempts_respect_limit(self):
        def post_attempt(_):
            with parking.app.test_client() as client:
                return self.login("wrong", client=client).status_code
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(post_attempt, range(8)))
        self.assertEqual(results.count(401), 4)
        self.assertEqual(results.count(429), 4)
        self.assertEqual(parking._admin_login_failures["127.0.0.1"][0], 5)

    def test_dashboard_poll_does_not_extend_absolute_session(self):
        self.login()
        self.session_clock += parking.ADMIN_SESSION_MAX_SEC - 1
        self.assertEqual(self.client.get("/api/admin/status").status_code, 200)
        with self.client.session_transaction() as session:
            self.assertEqual(session["admin_authenticated_at"], 1000000.0)
        self.session_clock += 1
        response = self.client.get("/api/admin/status")
        self.assertEqual(response.status_code, 401)
        self.assertIn("error", response.json)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assert_not_admin()
        self.assertEqual(self.client.get("/admin").status_code, 302)
        self.assertEqual(self.login().status_code, 302)

    def test_expired_session_cannot_mutate_parking_state(self):
        self.login()
        token = self.token()
        self.session_clock += parking.ADMIN_SESSION_MAX_SEC
        response = self.client.post("/sim_entry", data={
            "csrf_token": token, "vehicle_id": "CAR001", "bay": 1,
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(parking.state["bays"], [0, 0, 0, 0])
        self.mock_send.assert_not_called()
        self.mock_sync.assert_not_called()

    def test_legacy_or_invalid_session_timestamp_requires_relogin(self):
        for issued in (None, "invalid", self.session_clock + 10):
            with self.subTest(issued=issued):
                with self.client.session_transaction() as session:
                    session["is_admin"] = True
                    session["admin_authenticated_at"] = issued
                self.assertEqual(self.client.get("/admin").status_code, 302)
                self.assert_not_admin()

    def test_logout_requires_csrf_then_clears_authorization(self):
        self.login()
        self.assertEqual(self.client.post("/admin/logout").status_code, 400)
        self.assertEqual(self.client.get("/admin").status_code, 200)
        self.assertEqual(self.client.post("/admin/logout", data={"csrf_token": self.token()}).status_code, 302)
        self.assert_not_admin()
        self.assertEqual(self.client.get("/api/admin/status").status_code, 401)

    def test_admin_pages_and_status_are_not_cacheable(self):
        self.assertIn("no-store", self.client.get("/admin/login").headers["Cache-Control"])
        self.login()
        for route in ("/admin", "/api/admin/status"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response.headers["Cache-Control"])

    def test_driver_pages_still_public_after_admin_timeout(self):
        self.login()
        self.session_clock += parking.ADMIN_SESSION_MAX_SEC
        self.assertEqual(self.client.get("/api/admin/status").status_code, 401)
        for route in ("/", "/scan", "/my-parking", "/api/status"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 200)
