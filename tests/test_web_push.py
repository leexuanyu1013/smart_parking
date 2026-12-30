"""No external network. Exercise Flask, real transaction triggers and Web Push encoding."""

import base64
from contextlib import closing
import json
from pathlib import Path
import secrets
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from requests import Response
from test_concurrency import IsolatedParking
import driver_accounts
import parking_system as p
import parking_push as push

URL = "https://driver.example.org"
PATH = "/api/driver/alerts"


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Push(IsolatedParking, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(p, "BASE_DIR", str(Path(p.DB_FILE).parent)))
        self.enterContext(patch.object(p, "QUICK_DEMO", False))
        self.enterContext(patch.dict(p.app.config, TESTING=True, SESSION_COOKIE_SECURE=False))
        self.phone = p.app.test_client()
        self.admin = p.app.test_client()
        for client in (self.phone, self.admin):
            with client.session_transaction(base_url=URL) as s:
                s["_csrf_token"] = "test"
                if client is self.admin:
                    s.update(is_admin=True, admin_authenticated_at=p._admin_session_now())
        key = ec.generate_private_key(ec.SECP256R1()).public_key()
        self.sub = dict(
            endpoint="https://web.push.apple.com/test-subscription",
            keys=dict(
                auth=encoded(secrets.token_bytes(16)),
                p256dh=encoded(
                    key.public_bytes(
                        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
                    )
                ),
            ),
        )

    def post(self, path, client=None, **kwargs):
        client = client or self.phone
        with client.session_transaction(base_url=URL) as s:
            csrf = s.setdefault("_csrf_token", "test")
        return client.post(path, base_url=URL, headers={"X-CSRF-Token": csrf}, **kwargs)

    def demo(self):
        driver_accounts.configure_demo(p)
        p.init_db()
        self.assertEqual(self.post("/drivers/quick", data=dict(vehicle="CAR001")).status_code, 303)

    def enable(self, guest=False):
        response = self.post(
            PATH + ("?guest=1" if guest else ""), json=dict(action="on", subscription=self.sub)
        )
        self.assertEqual(response.status_code, 200, response.data)

    def send(self, code=201):
        with patch.object(push, "deliver", return_value=code) as mock:
            push.process_one(p)
            return mock.call_args.args[1]["kind"] if mock.called else None

    def test_protect_subscription(self):
        self.assertEqual(self.phone.post(PATH, base_url=URL, json={}).status_code, 400)
        self.assertEqual(self.post(PATH, json=dict(action="on")).status_code, 403)
        self.assertEqual(self.post(PATH + "?guest=1", json=dict(action="on")).status_code, 403)

    def test_no_arbitrary_urls(self):
        self.demo()
        for url in (
            "https://localhost:5051/esp",
            "https://fcm.googleapis.com@evil.example/test-test",
            "https://web.push.apple.com.evil.example/test-test",
            "http://web.push.apple.com/test-test",
        ):
            self.sub["endpoint"] = url
            self.assertEqual(
                self.post(PATH, json=dict(action="on", subscription=self.sub)).status_code, 400
            )

    def test_encrypted_delivery_and_stable_key(self):
        self.demo()
        key = self.phone.get(PATH, base_url=URL).json["key"]
        self.assertEqual(key, self.phone.get(PATH, base_url=URL).json["key"])
        self.enable()
        response = Response()
        response.status_code = 201
        with patch("requests.Session.send", return_value=response) as send:
            self.assertTrue(push.process_one(p))
            req = send.call_args.args[0]
            self.assertEqual(req.headers["Content-Encoding"], "aes128gcm")
            self.assertIn("vapid", req.headers["Authorization"])
            self.assertNotIn(push.MESSAGES["test"].encode(), req.body)
            self.assertFalse(send.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.phone.get(PATH, base_url=URL).json["status"], "accepted")

    def test_events_and_no_poll_duplicates(self):
        self.demo()
        self.enable()
        self.assertEqual(self.send(), "test")
        self.insert_session("CAR002", 2)
        self.assertIsNone(self.send())
        sid = self.insert_session(bay=None)
        self.assertEqual(self.send(), "entry")
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE parking_sessions SET bay_number=1 WHERE session_id=?", (sid,))
        self.assertEqual(self.send(), "bay")
        p.state["bays"][0] = 1
        self.assertTrue(p.prepare_exit("CAR001"))
        self.assertEqual(self.send(), "due")
        self.assertEqual(self.post("/api/drivers/pay", data=dict(session_id=sid)).status_code, 200)
        self.assertEqual(self.send(), "paid")
        self.assertTrue(p.finalize_exit(expected_session_id=sid))
        self.assertEqual(self.send(), "complete")
        self.phone.get("/api/drivers/visits", base_url=URL)
        self.assertIsNone(self.send())

    def test_quick_switch_discards_queue(self):
        self.demo()
        self.enable()
        self.post("/drivers/quick", data=dict(vehicle="CAR002"))
        self.assertIsNone(self.send())
        self.insert_session()
        self.assertIsNone(self.send())

    def test_logout(self):
        self.demo()
        self.enable()
        self.post("/drivers/logout")
        self.assertIsNone(self.send())

    def test_guest_replacement(self):
        sid = self.insert_session()
        route = f"/api/admin/pass/{sid}/"
        pin = self.post(route + "reveal", self.admin).json["pin"]
        self.post("/api/driver/unlock", json=dict(vehicle_id="CAR001", pin=pin))
        self.enable(True)
        self.assertEqual(self.send(), "test")
        self.post(route + "replace", self.admin)
        self.assertTrue(p.prepare_exit("CAR001"))
        self.assertIsNone(self.send())

    def test_guest_final_alert(self):
        sid = self.insert_session()
        pin = self.post(f"/api/admin/pass/{sid}/reveal", self.admin).json["pin"]
        self.post("/api/driver/unlock", json=dict(vehicle_id="CAR001", pin=pin))
        self.enable(True)
        self.assertEqual(self.send(), "test")
        with closing(p.get_conn()) as db, db:
            db.execute(
                "UPDATE parking_sessions SET session_status='CANCELLED' WHERE session_id=?", (sid,)
            )
        self.assertEqual(self.send(), "cancel")
        with closing(p.get_conn()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM push_clients").fetchone())

    def test_retry_and_remove_gone(self):
        self.demo()
        self.enable()
        self.assertEqual(self.send(503), "test")
        self.assertIsNone(self.send())
        with patch.object(push.time, "time", return_value=time.time() + 15):
            self.assertEqual(self.send(410), "test")
        self.assertEqual(self.phone.get(PATH, base_url=URL).json["status"], "off")

    def test_opt_out(self):
        self.demo()
        self.enable()
        self.post(PATH, json=dict(action="off"))
        self.assertIsNone(self.send())

    def test_free_and_rollback(self):
        self.demo()
        self.enable()
        self.send()
        with closing(p.get_conn()) as db:
            db.execute(
                "INSERT INTO parking_sessions(vehicle_id,entry_time,session_status,payment_status) VALUES('CAR001','test','ACTIVE','UNPAID')"
            )
            db.rollback()
        self.assertIsNone(self.send())
        sid = self.insert_session()
        self.assertEqual(self.send(), "parked")
        with closing(p.get_conn()) as db, db:
            db.execute("UPDATE parking_sessions SET billing_mode='real' WHERE session_id=?", (sid,))
        self.assertTrue(p.prepare_exit("CAR001"))
        self.assertEqual(self.send(), "free")

    def test_manifest(self):
        manifest = json.loads(self.phone.get("/parking.webmanifest", base_url=URL).data)
        self.assertEqual(manifest["display"], "standalone")
        self.assertNotIn("invite", str(manifest))
        self.assertIn("showNotification", self.phone.get("/parking-sw.js", base_url=URL).text)

    def test_normal_account_link_and_expiry(self):
        self.post(
            "/drivers/auth", data=dict(action="register", username="alex", password="example-test-123")
        )
        self.post("/drivers/request", data=dict(vehicle="CAR002"))
        with closing(p.get_conn()) as db:
            code = db.execute("SELECT pair_code FROM drivers").fetchone()[0]
        self.assertEqual(
            self.post(
                "/admin/drivers",
                self.admin,
                data=dict(action="approve", username="alex", vehicle="CAR002", code=code, verified=1),
            ).status_code,
            303,
        )
        self.enable()
        self.send()
        self.insert_session("CAR002", 2)
        self.assertEqual(self.send(), "parked")
        with patch.object(push.time, "time", return_value=time.time() + 9 * 3600):
            self.assertEqual(self.phone.get(PATH, base_url=URL).status_code, 403)

    def test_old_due_notice_skipped_after_payment(self):
        self.demo()
        self.enable()
        self.send()
        sid = self.prepare_checkout()
        self.assertTrue(p.complete_payment(expected_session_id=sid))
        self.assertIsNone(self.send())
        self.assertIsNone(self.send())
        self.assertEqual(self.send(), "paid")

    def test_launch_clears_previous_clients(self):
        self.demo()
        self.enable()
        with patch.object(push.threading, "Thread"):
            push.start(p)
        self.assertIsNone(self.send())
        self.assertEqual(self.phone.get(PATH, base_url=URL).json["status"], "off")

    def test_standalone_invitation_recovery(self):
        from flask import Flask
        from serve_waitress import configure_demo_access

        app = Flask("installation")
        key = secrets.token_urlsafe(32)
        configure_demo_access(app, key)
        client = app.test_client()
        response = client.get("/parking-app", base_url=URL)
        self.assertIn("Private phone link", response.text)
        self.assertNotIn(key, response.text)
        for path in ("/drivers", "/api/driver/alerts", "/admin"):
            self.assertEqual(client.get(path, base_url=URL).status_code, 403)
