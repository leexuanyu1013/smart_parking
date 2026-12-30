"""Opt-in driver Web Push. Only the background worker contacts push services."""

import base64
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from flask import Response, g, jsonify, redirect, request, session

MESSAGES = {
    "test": "Alerts are on for this visit or driver login.",
    "entry": "Entry recorded. Check your parking pass.",
    "bay": "Your bay has been updated.",
    "parked": "Parking confirmed. Your bay is available in the portal.",
    "due": "Your fee is ready. Open your pass to pay.",
    "paid": "Payment confirmed. Wait for the barrier to open fully.",
    "free": "No payment due. Wait for the barrier to open fully.",
    "complete": "Visit complete. Thank you for parking with us!",
    "cancel": "Your visit was cancelled. Contact the operator if needed.",
    "reset": "Checkout was reset. Check your parking pass.",
}
ENDPOINT = re.compile(
    r"https://(?:web\.push\.apple\.com|fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com)"
    r"/[a-zA-Z0-9_./:~%+=?&-]{8,2800}"
)
_key_lock = threading.Lock()


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS push_clients(
        id TEXT PRIMARY KEY, endpoint TEXT UNIQUE, info TEXT, origin TEXT,
        driver INTEGER, visit INTEGER, version TEXT, expires REAL, status TEXT,
        CHECK ((driver IS NULL) != (visit IS NULL)))""")
    db.execute("""CREATE TABLE IF NOT EXISTS push_events(
        id INTEGER PRIMARY KEY, client TEXT REFERENCES push_clients(id) ON DELETE CASCADE,
        visit INTEGER, kind TEXT, created INTEGER DEFAULT (strftime('%s','now')),
        attempts INTEGER DEFAULT 0, due INTEGER DEFAULT 0)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS push_logout AFTER UPDATE OF login_token ON drivers
        WHEN OLD.login_token IS NOT NEW.login_token
        BEGIN DELETE FROM push_clients WHERE driver=NEW.id; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS push_new_pin AFTER INSERT ON driver_passes
        BEGIN DELETE FROM push_clients WHERE visit=NEW.session_id AND version!=NEW.version; END""")
    # Queue in the transaction that changes the visit. No polling or network in gate code.
    for name, operation, condition, kind, owner in (
        (
            "entry",
            "INSERT",
            "NEW.session_status='ACTIVE'",
            "CASE WHEN NEW.bay_number IS NULL THEN 'entry' ELSE 'parked' END",
            "SELECT driver_id FROM vehicle_links WHERE vehicle_id=NEW.vehicle_id AND revoked_at IS NULL",
        ),
        (
            "change",
            "UPDATE OF session_status,bay_number",
            """OLD.session_status!=NEW.session_status OR
            (NEW.session_status='ACTIVE' AND OLD.bay_number IS NOT NEW.bay_number)""",
            """CASE NEW.session_status
            WHEN 'ACTIVE' THEN CASE WHEN OLD.session_status='ACTIVE' THEN 'bay' ELSE 'reset' END
            WHEN 'PAYMENT_PENDING' THEN 'due'
            WHEN 'EXIT_AUTHORIZED' THEN CASE WHEN NEW.parking_fee=0 THEN 'free' ELSE 'paid' END
            WHEN 'COMPLETED' THEN 'complete' WHEN 'CANCELLED' THEN 'cancel' END""",
            """SELECT l.driver_id FROM driver_visits v JOIN vehicle_links l ON l.id=v.link_id
            WHERE v.session_id=NEW.session_id AND l.revoked_at IS NULL""",
        ),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS push_{name} AFTER {operation} ON parking_sessions
            WHEN {condition} BEGIN
            INSERT INTO push_events(client,visit,kind)
            SELECT id, NEW.session_id, {kind} FROM push_clients
            WHERE visit=NEW.session_id OR driver IN ({owner});
            END""")


def validate(data):
    if not isinstance(data, dict) or not isinstance(data.get("endpoint"), str):
        raise ValueError()
    if not ENDPOINT.fullmatch(data["endpoint"]) or not isinstance(data.get("keys"), dict):
        raise ValueError()
    keys = {}
    for name, size in (("auth", 16), ("p256dh", 65)):
        value = data["keys"].get(name)
        if not isinstance(value, str) or not re.fullmatch(r"[\w-]{20,90}={0,2}", value, re.ASCII):
            raise ValueError()
        raw = base64.urlsafe_b64decode(value + "===")
        if len(raw) != size or (name == "p256dh" and raw[0] != 4):
            raise ValueError()
        keys[name] = value
    from cryptography.hazmat.primitives.asymmetric import ec

    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    return dict(endpoint=data["endpoint"], keys=keys)


def vapid(p):
    from py_vapid import Vapid

    path = Path(p.BASE_DIR) / "parking_vapid.pem"
    with _key_lock:
        if not path.exists():
            key = Vapid()
            key.generate_keys()
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(key.private_pem())
        return Vapid.from_file(str(path))


def deliver(p, item):
    import requests
    from pywebpush import webpush, WebPushException

    class Direct(requests.Session):
        def send(self, req, **kwargs):
            kwargs["allow_redirects"] = False
            return super().send(req, **kwargs)

    with Direct() as client:
        try:
            result = webpush(
                subscription_info=validate(json.loads(item["info"])),
                data=json.dumps(dict(body=MESSAGES[item["kind"]], guest=item["driver"] is None)),
                vapid_private_key=vapid(p),
                vapid_claims={"sub": os.getenv("PARKING_PUSH_CONTACT") or item["origin"]},
                timeout=5,
                ttl=60,
                requests_session=client,
            )
            return result.status_code
        except WebPushException as exc:
            return exc.response.status_code if exc.response is not None else 503


def process_one(p):
    now = int(time.time())
    with closing(p.get_conn()) as db:
        item = db.execute(
            """SELECT e.id AS event,e.visit AS sid,e.kind,e.created,e.attempts,c.*
            FROM push_events e JOIN push_clients c ON c.id=e.client
            WHERE e.due<=? ORDER BY e.id LIMIT 1""",
            (now,),
        ).fetchone()
        if not item:
            return False
        sid, kind = item["sid"], item["kind"]
        if item["expires"] <= time.time():
            with db:
                db.execute("DELETE FROM push_clients WHERE id=?", (item["id"],))
            return True
        obsolete = now - item["created"] > 90 or kind not in MESSAGES
        if sid:
            row = db.execute(
                "SELECT session_status FROM parking_sessions WHERE session_id=?", (sid,)
            ).fetchone()
            expected = {
                "due": "PAYMENT_PENDING",
                "entry": "ACTIVE",
                "bay": "ACTIVE",
                "parked": "ACTIVE",
                "reset": "ACTIVE",
                "cancel": "CANCELLED",
                "complete": "COMPLETED",
            }
            obsolete |= not row or (kind in expected and row[0] != expected[kind])
            if kind in ("paid", "free"):
                obsolete |= not row or row[0] != "EXIT_AUTHORIZED"
            if item["driver"] is not None:
                obsolete |= not db.execute(
                    """SELECT 1 FROM driver_visits v JOIN vehicle_links l
                    ON v.link_id=l.id WHERE v.session_id=? AND l.driver_id=? AND l.revoked_at IS NULL""",
                    (sid, item["driver"]),
                ).fetchone()
        if item["visit"] and kind not in ("complete", "cancel"):
            obsolete |= not db.execute(
                "SELECT 1 FROM driver_passes WHERE session_id=? AND version=?",
                (item["visit"], item["version"]),
            ).fetchone()
        if obsolete:
            with db:
                db.execute("DELETE FROM push_events WHERE id=?", (item["event"],))
            return True
        try:
            code = deliver(p, item)
        except Exception:
            code = 503  # Do not log subscription endpoints, keys or payloads.
        with db:
            if code in (404, 410) or (
                item["visit"] and kind in ("complete", "cancel") and 200 <= code < 300
            ):
                db.execute("DELETE FROM push_clients WHERE id=?", (item["id"],))
            elif (code == 429 or code >= 500) and item["attempts"] < 2:
                db.execute(
                    "UPDATE push_events SET attempts=attempts+1,due=? WHERE id=?",
                    (int(time.time()) + (10 if not item["attempts"] else 40), item["event"]),
                )
            else:
                status = "accepted" if 200 <= code < 300 else "failed"
                db.execute("UPDATE push_clients SET status=? WHERE id=?", (status, item["id"]))
                db.execute("DELETE FROM push_events WHERE id=?", (item["event"],))
        return True


def start(p):
    # A new invitation or tunnel requires fresh consent. Never replay an old queue.
    with closing(p.get_conn()) as db, db:
        db.execute("DELETE FROM push_clients")

    def worker():
        cleanup = 0
        while True:
            try:
                if time.monotonic() >= cleanup:
                    with closing(p.get_conn()) as db, db:
                        db.execute("DELETE FROM push_clients WHERE expires<=?", (time.time(),))
                    cleanup = time.monotonic() + 60
                if process_one(p):
                    continue
            except sqlite3.Error:
                time.sleep(2)
            time.sleep(1)

    threading.Thread(target=worker, name="web-push", daemon=True).start()


def owner(p, db, guest):
    if guest:
        grant = p._driver_grant()
        if (
            grant
            and db.execute(
                """SELECT 1 FROM driver_passes d JOIN parking_sessions s USING(session_id)
            WHERE d.session_id=? AND d.version=? AND d.verifier IS NOT NULL AND s.vehicle_id=?
            AND s.session_status IN (?,?,?)""",
                (grant[1], grant[2], grant[0], *p.OPEN_STATES),
            ).fetchone()
        ):
            return None, grant[1], grant[2], grant[3]
    else:
        row = db.execute(
            "SELECT id,expires FROM drivers WHERE login_token=? AND expires>?",
            (session.get("member"), time.time()),
        ).fetchone()
        if row:
            return row[0], None, None, row[1]


def install(p):
    app = p.app

    @app.before_request
    def remember_push():
        g.old_push = session.get("push_id")

    @app.after_request
    def detach_push(response):
        previous = getattr(g, "old_push", None)
        if previous and (
            previous != session.get("push_id")
            or (
                response.status_code < 400
                and request.endpoint
                in ("driver_logout", "driver_lock", "driver_unlock", "driver_auth", "quick_driver")
            )
        ):
            with closing(p.get_conn()) as db, db:
                db.execute("DELETE FROM push_clients WHERE id=?", (previous,))
            if previous == session.get("push_id"):
                session.pop("push_id", None)
        return response

    @app.route("/api/driver/alerts", methods=["GET", "POST"])
    def alerts():
        guest = request.args.get("guest") == "1"
        current = session.get("push_id")
        with closing(p.get_conn()) as db, db:
            if request.method == "POST":
                db.execute("BEGIN IMMEDIATE")
                data = request.get_json(silent=True)
                if not isinstance(data, dict):
                    return jsonify(error="Invalid request."), 400
                if data.get("action") == "off":
                    db.execute("DELETE FROM push_clients WHERE id=?", (current,))
                    session.pop("push_id", None)
                    return jsonify(status="off")
            grant = owner(p, db, guest)
            if not grant:
                return jsonify(error="Open your driver account or unlock your pass first."), 403
            if request.method == "GET":
                try:
                    from cryptography.hazmat.primitives import serialization as fmt

                    public = vapid(p).public_key.public_bytes(
                        fmt.Encoding.X962, fmt.PublicFormat.UncompressedPoint
                    )
                except Exception:
                    return jsonify(error="Push configuration unavailable."), 503
                row = db.execute(
                    """SELECT status FROM push_clients WHERE id=? AND driver IS ?
                    AND visit IS ? AND version IS ? AND expires>?""",
                    (current, *grant[:3], time.time()),
                ).fetchone()
                return jsonify(
                    key=base64.urlsafe_b64encode(public).decode().rstrip("="),
                    status=row[0] if row else "off",
                )
            if data.get("action") != "on":
                return jsonify(error="Unknown action."), 400
            try:
                sub = validate(data.get("subscription"))
            except ValueError:
                return jsonify(error="Unsupported or invalid push subscription."), 400
            origin = re.sub(r":\d+$", "", request.host_url.rstrip("/"))
            if not re.fullmatch(r"https://[a-zA-Z0-9.-]+", origin):
                return jsonify(error="Open the private HTTPS link on your phone."), 400
            # Bound per-login delivery even if a browser keeps changing endpoints.
            if grant[0] is not None:
                db.execute("DELETE FROM push_clients WHERE driver=?", (grant[0],))
            else:
                db.execute("DELETE FROM push_clients WHERE visit=?", (grant[1],))
            # A subscription is private to one browser and one login at a time.
            db.execute("DELETE FROM push_clients WHERE id=? OR endpoint=?", (current, sub["endpoint"]))
            client = secrets.token_urlsafe(24)
            db.execute(
                """INSERT INTO push_clients
                (id,endpoint,info,origin,driver,visit,version,expires,status)
                VALUES(?,?,?,?,?,?,?,?,'queued')""",
                (client, sub["endpoint"], json.dumps(sub), origin, *grant),
            )
            db.execute("INSERT INTO push_events(client,kind) VALUES(?,'test')", (client,))
            session["push_id"] = client
            return jsonify(status="queued")

    @app.get("/parking-app")
    def parking_app():
        return redirect("/")

    @app.get("/parking.webmanifest")
    def push_manifest():
        return Response(
            json.dumps(
                dict(
                    name="Smart Parking",
                    short_name="Parking",
                    id="/parking-app",
                    start_url="/parking-app",
                    scope="/",
                    display="standalone",
                    theme_color="#090b10",
                    background_color="#090b10",
                    icons=[dict(src="/parking-icon.svg", sizes="any", type="image/svg+xml")],
                )
            ),
            mimetype="application/manifest+json",
        )

    @app.get("/parking-icon.svg")
    def push_icon():
        return Response(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            '<rect width="128" height="128" rx="24" fill="#ffc329"/>'
            '<path fill="#090b10" fill-rule="evenodd" d="M38 104V24H70a26 26 0 010 52H56V104ZM56 41V59H70a9 9 0 000-18Z"/></svg>',
            mimetype="image/svg+xml",
        )

    @app.get("/parking-sw.js")
    def push_worker():
        return Response(WORKER, mimetype="application/javascript")

    @app.get("/parking-alerts.js")
    def push_script():
        return Response(CONTROLS, mimetype="application/javascript")


WORKER = """
self.addEventListener('install',e=>e.waitUntil(self.skipWaiting()));
self.addEventListener('push',event=>{
  let data={};
  try { data=event.data.json(); } catch {}
  event.waitUntil(self.registration.showNotification('Smart Parking',{
    body:data.body || 'Open the portal to check your visit.',
    data:{guest:!!data.guest}
  }));
});
self.addEventListener('notificationclick',event=>{
  event.notification.close();
  const path=event.notification.data?.guest?'/my-parking':'/drivers';
  event.waitUntil((async()=>{
    const url=new URL(path,self.location.origin).href;
    const tabs=await clients.matchAll({type:'window',includeUncontrolled:true});
    const tab=tabs.find(c=>c.url===url);
    if(tab)return tab.focus();
    return clients.openWindow(url);
  })());
});
"""

CONTROLS = """
(()=>{
 const panel=document.getElementById('parking-alerts');
 const guest=panel.dataset.guest==='1';
 const api='/api/driver/alerts'+(guest?'?guest=1':'');
 const btn=panel.querySelector('button'), info=panel.querySelector('p');
 const ios=/iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform==='MacIntel' && navigator.maxTouchPoints>1);
 let registration, key, enabled=false, timer, generation=0;
 async function call(data){
   const res=await fetch(api,data?{method:'POST',headers:{'Content-Type':'application/json',
     'X-CSRF-Token':panel.dataset.csrf},body:JSON.stringify(data)}:{cache:'no-store'});
   if(!res.headers.get('content-type')?.includes('application/json'))throw Error('Reopen the latest private link.');
   const result=await res.json();
   if(!res.ok)throw Error(result.error||'Refresh and try again.');
   return result;
 }
 function display(on,text){
   enabled=on;btn.textContent=on?'Turn off alerts':'Enable alerts';
   btn.disabled=false;info.textContent=text;
 }
 async function init(){
   const id=++generation;
   clearTimeout(timer);
   if(panel.hidden)return;
   btn.disabled=true;
   if(location.protocol!=='https:'){info.textContent='Open the private HTTPS link on your phone for alerts.';return}
   if(ios && !navigator.standalone && !matchMedia('(display-mode: standalone)').matches){
     info.textContent='In Safari, tap Share → Add to Home Screen. Open the new icon and choose your car there.';return;
   }
   if(!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)){
     info.textContent='This browser does not support Web Push. You can still use the portal.';return;
   }
   try{
     const state=await call();
     await navigator.serviceWorker.register('/parking-sw.js',{scope:'/'});
     registration=await navigator.serviceWorker.ready;
     const sub=await registration.pushManager.getSubscription();
     if(id!==generation)return;
     key=Uint8Array.from(atob(state.key.replaceAll('-','+').replaceAll('_','/')+'='),c=>c.charCodeAt(0));
     const on=state.status!=='off' && !!sub;
     display(on,on?(state.status==='failed'?'Delivery failed. Turn alerts off and enable again.':
       state.status==='queued'?'Test queued. Waiting for the push service.':'Alerts enabled for this login.'):
       'Get visit and checkout updates on this device. No PIN or plate appears in alerts.');
     if(on && state.status==='queued')timer=setTimeout(init,4000);
   }catch(e){info.textContent=e.message||'Alerts unavailable. Refresh to retry.'}
 }
 btn.onclick=async()=>{
   clearTimeout(timer);++generation;btn.disabled=true;
   try{
     if(enabled){
       await call({action:'off'});
       const sub=await registration.pushManager.getSubscription();
       if(sub)await sub.unsubscribe();
       display(false,'Alerts off.');return;
     }
     const permission=await Notification.requestPermission();
     if(permission!=='granted'){display(false,'Allow notifications in your browser or device settings.');return}
     let sub=await registration.pushManager.getSubscription();
     if(sub && String(new Uint8Array(sub.options.applicationServerKey))!==String(key)){
       await sub.unsubscribe();sub=null;
     }
     if(!sub)sub=await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
     await call({action:'on',subscription:sub.toJSON()});
     display(true,'Test notification queued.');timer=setTimeout(init,3000);
   }catch(e){display(enabled,e.message||'Could not change alerts. Try again.')}
 };
 panel.addEventListener('access',init);
 init();
})();
"""
