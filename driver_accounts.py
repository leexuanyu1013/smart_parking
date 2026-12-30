"""Driver accounts and in-person vehicle linking. All data lives in the active parking DB."""
from contextlib import closing
from pathlib import Path
import re
import secrets
import time

from flask import abort, jsonify, redirect, render_template_string, request, session
from werkzeug.security import check_password_hash, generate_password_hash

VEHICLES = ("CAR001", "CAR002", "CAR003", "CAR004")
LOGIN_SECONDS = 8 * 3600
PAIR_SECONDS = 600


def configure_demo(p):
    """Select the demo database before any runtime workers start."""
    filename = "parking_demo_hardware.db" if p.USE_SERIAL else "parking_demo.db"
    target = Path(p.BASE_DIR) / filename
    if target.is_symlink() or (target.exists() and target.stat().st_nlink != 1):
        raise RuntimeError("Demo database must be a separate file")
    p.DB_FILE = str(target)
    p.QUICK_DEMO = True


def seed_demo(db):
    # Never adopt a normal database or an existing user's login.
    db.execute("CREATE TABLE IF NOT EXISTS demo_roster(vehicle TEXT PRIMARY KEY, driver INTEGER UNIQUE)")
    if not db.execute("SELECT 1 FROM demo_roster").fetchone():
        if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
               for table in ("drivers", "parking_sessions", "vehicle_links")):
            raise RuntimeError("Refusing to reuse non-demo records")
        for index, car in enumerate(VEHICLES, 1):
            uid = db.execute("INSERT INTO drivers(username,password_hash) VALUES(?,?)",
                             (f"driver{index}", "!")).lastrowid
            db.execute("INSERT INTO vehicle_links(vehicle_id,driver_id) VALUES(?,?)", (car, uid))
            db.execute("INSERT INTO demo_roster VALUES(?,?)", (car, uid))
    for car in VEHICLES:
        if not db.execute("""SELECT 1 FROM demo_roster r JOIN vehicle_links l
            ON l.vehicle_id=r.vehicle AND l.driver_id=r.driver JOIN drivers d ON d.id=r.driver
            WHERE r.vehicle=? AND d.password_hash='!' AND l.revoked_at IS NULL""", (car,)).fetchone():
            raise RuntimeError("Demo vehicle links are incomplete")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS drivers (
        id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
        failures INTEGER DEFAULT 0, blocked_until REAL DEFAULT 0,
        login_token TEXT UNIQUE, expires REAL, pair_code TEXT UNIQUE, requested TEXT, deadline REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vehicle_links (
        id INTEGER PRIMARY KEY, vehicle_id TEXT NOT NULL, driver_id INTEGER NOT NULL REFERENCES drivers(id),
        linked_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked_at TEXT)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_driver_per_vehicle
        ON vehicle_links(vehicle_id) WHERE revoked_at IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS driver_visits (
        session_id INTEGER PRIMARY KEY REFERENCES parking_sessions(session_id) ON DELETE CASCADE,
        link_id INTEGER NOT NULL REFERENCES vehicle_links(id))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS attach_future_driver
        AFTER INSERT ON parking_sessions WHEN NEW.session_status='ACTIVE'
        BEGIN
            INSERT INTO driver_visits(session_id,link_id)
            SELECT NEW.session_id,id FROM vehicle_links
            WHERE vehicle_id=NEW.vehicle_id AND revoked_at IS NULL;
        END""")


def identity(db):
    return db.execute("""SELECT id,username,requested,pair_code,deadline FROM drivers
        WHERE login_token=? AND expires>?""", (session.get("member"), time.time())).fetchone()


def install(p):
    app = p.app
    dummy = generate_password_hash(secrets.token_urlsafe(24))

    @app.before_request
    def separate_demo_routes():
        if p.QUICK_DEMO and request.endpoint in {"driver_auth", "request_link", "verify_drivers"}:
            abort(404)

    @app.post("/drivers/quick")
    def quick_driver():
        if not p.QUICK_DEMO:
            abort(404)
        car = request.form.get("vehicle")
        if car not in VEHICLES:
            abort(400)
        token = secrets.token_urlsafe(32)
        with closing(p.get_conn()) as db, db:
            changed = db.execute("""UPDATE drivers SET login_token=?, expires=?
                WHERE password_hash='!' AND id IN (
                    SELECT r.driver FROM demo_roster r JOIN vehicle_links l
                    ON l.vehicle_id=r.vehicle AND l.driver_id=r.driver
                    WHERE r.vehicle=? AND l.revoked_at IS NULL)""",
                (token, time.time()+LOGIN_SECONDS, car)).rowcount
            if changed != 1:
                abort(409)
            db.execute("UPDATE drivers SET login_token=NULL WHERE login_token=?", (session.get("member"),))
        session.clear()
        session["member"] = token
        return redirect("/drivers", 303)

    def page(**data):
        return render_template_string(PAGE, demo=p.QUICK_DEMO, csrf=p.csrf_token_value(), vehicles=VEHICLES, **data)

    @app.get("/drivers")
    def drivers():
        with closing(p.get_conn()) as db:
            user = identity(db)
            if p.QUICK_DEMO and not user:
                return redirect("/")
            links = [] if not user else db.execute("""SELECT vehicle_id FROM vehicle_links
                WHERE driver_id=? AND revoked_at IS NULL ORDER BY vehicle_id""", (user["id"],)).fetchall()
            return page(user=user, links=links, now=time.time())

    @app.post("/drivers/auth")
    def driver_auth():
        name = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        action = request.form.get("action")
        if action not in ("register", "login") or not re.fullmatch(r"[a-z0-9_]{3,24}", name) or not 4 <= len(password) <= 128:
            return page(error="Use 3–24 letters, digits or underscores and a password of at least 4 characters."), 400
        # Existing passwords up to 128 characters remain valid for sign-in.
        if action == "register" and len(password) > 20:
            return page(error="New passwords must be 4–20 characters."), 400
        with closing(p.get_conn()) as db:
            row = db.execute("SELECT * FROM drivers WHERE username=?", (name,)).fetchone()
            if row and row["blocked_until"] > time.time():
                return page(error="Too many attempts. Try again in five minutes."), 429
            # Run password hashing outside the write transaction.
            if action == "register":
                hashed = generate_password_hash(password)
            else:
                valid = check_password_hash(row["password_hash"] if row else dummy, password)
            db.execute("BEGIN IMMEDIATE")
            if action == "register":
                if not db.execute("INSERT OR IGNORE INTO drivers(username,password_hash) VALUES(?,?)",
                                  (name, hashed)).rowcount:
                    return page(error="Username unavailable. Sign in or choose another."), 409
            elif not row or not valid:
                db.execute("""UPDATE drivers SET failures=(failures+1)%5,
                    blocked_until=CASE WHEN failures>=4 THEN ? ELSE blocked_until END
                    WHERE username=? AND blocked_until<=?""", (time.time()+300, name, time.time()))
                db.commit()
                return page(error="Check your username and password."), 403
            token = secrets.token_urlsafe(32)
            if not db.execute("""UPDATE drivers SET login_token=?, expires=?, failures=0,
                blocked_until=0 WHERE username=? AND blocked_until<=?""",
                              (token, time.time()+LOGIN_SECONDS, name, time.time())).rowcount:
                return page(error="Try again later."), 429
            db.commit()
        session.pop("driver_pass", None)
        session["member"] = token
        return redirect("/drivers", 303)

    @app.post("/drivers/logout")
    def driver_logout():
        with closing(p.get_conn()) as db, db:
            db.execute("""UPDATE drivers SET login_token=NULL, pair_code=NULL, requested=NULL
                          WHERE login_token=?""", (session.pop("member", None),))
        session.pop("driver_pass", None)
        return redirect("/" if p.QUICK_DEMO else "/my-parking", 303)

    @app.post("/drivers/request")
    def request_link():
        vid = request.form.get("vehicle")
        if vid not in VEHICLES:
            return page(error="Choose a valid vehicle."), 400
        with closing(p.get_conn()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = identity(db)
            if not user:
                return redirect("/drivers", 303)
            code = secrets.token_hex(5).upper()
            db.execute("UPDATE drivers SET requested=?,pair_code=?,deadline=? WHERE id=?",
                       (vid, code, time.time()+PAIR_SECONDS, user["id"]))
        return redirect("/drivers", 303)

    @app.route("/admin/drivers", methods=["GET", "POST"])
    @p.admin_required
    def verify_drivers():
        with closing(p.get_conn()) as db, db:
            if request.method == "POST":
                vid = request.form.get("vehicle")
                if request.form.get("verified") != "1" or vid not in VEHICLES:
                    return page(admin=True, error="Verify the driver and vehicle before confirming."), 400
                db.execute("BEGIN IMMEDIATE")
                if db.execute("""SELECT 1 FROM parking_sessions WHERE vehicle_id=?
                        AND session_status IN (?,?,?)""", (vid, *p.OPEN_STATES)).fetchone():
                    return page(admin=True, error="Finish this vehicle’s open visit first."), 409
                if request.form.get("action") == "revoke":
                    changed = db.execute("""UPDATE vehicle_links SET revoked_at=CURRENT_TIMESTAMP
                        WHERE id=? AND vehicle_id=? AND revoked_at IS NULL""",
                        (p.parse_optional_int(request.form.get("link")), vid)).rowcount
                elif request.form.get("action") == "approve":
                    code = request.form.get("code","").strip().upper()
                    changed = db.execute("""INSERT OR IGNORE INTO vehicle_links(vehicle_id,driver_id)
                        SELECT requested,id FROM drivers WHERE username=? AND requested=? AND pair_code=?
                        AND deadline>? AND expires>?""", (request.form.get("username","").strip().lower(),
                        vid, code, time.time(), time.time())).rowcount
                else:
                    changed = 0
                if not changed:
                    return page(admin=True, error="Check the code, username, vehicle and current links."), 409
                db.execute("UPDATE drivers SET requested=NULL,pair_code=NULL WHERE requested=?", (vid,))
                return redirect("/admin/drivers", 303)
            links = db.execute("""SELECT l.id,l.vehicle_id,d.username FROM vehicle_links l
                JOIN drivers d ON d.id=l.driver_id WHERE revoked_at IS NULL ORDER BY vehicle_id""").fetchall()
            return page(admin=True, links=links)

    @app.get("/api/drivers/visits")
    def driver_visits():
        with closing(p.get_conn()) as db:
            db.execute("BEGIN")
            user = identity(db)
            if not user:
                return jsonify(error="Sign in again."), 401
            rows = db.execute("""SELECT s.session_id,s.vehicle_id,s.bay_number,s.entry_time,
                s.exit_time,s.session_status,s.payment_status,s.parking_fee,s.payment_time,
                s.billing_mode,s.billing_time,s.duration_minutes FROM driver_visits v
                JOIN parking_sessions s USING(session_id) JOIN vehicle_links l ON l.id=v.link_id
                WHERE l.driver_id=? AND (l.revoked_at IS NULL OR s.session_status='COMPLETED')
                AND s.session_status!='CANCELLED'
                ORDER BY (s.session_status='COMPLETED'),s.session_id DESC LIMIT 54""",
                (user["id"],)).fetchall()
            return jsonify(visits=[dict(r, duration=p.billed_label(r)) for r in rows])

    @app.post("/api/drivers/pay")
    @p.wifi_bridge.serialized
    def member_payment():
        sid = p.parse_optional_int(request.form.get("session_id"))
        if not sid:
            return jsonify(error="Invalid session."), 400
        with closing(p.get_conn()) as db:
            if not identity(db):
                return jsonify(error="Sign in again."), 401
        if not p.complete_payment(source="Registered driver", expected_session_id=sid,
                                  member_token=session["member"]):
            return jsonify(error="Checkout unavailable. Verify the vehicle at the exit."), 409
        return jsonify(success=True)


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="manifest" href="/parking.webmanifest"><meta name="theme-color" content="#090b10">
<title>Smart Parking · {{ 'Vehicle links' if admin else 'Driver account' }}</title>
<style>
*{box-sizing:border-box}body{background:#090b10;color:#f7f8fb;font:16px/1.5 system-ui;margin:auto;padding:24px 16px;max-width:800px}
header,article{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
header{border-bottom:1px solid #745b16;padding-bottom:18px}b,a,small,output{color:#ffcb36}
b,small{font-weight:800;letter-spacing:.09em}a{font-weight:600}h1,h2,p{margin:0 0 12px}h1{font-size:26px}h2{font-size:20px}
section{padding:20px;border:1px solid #303747;border-radius:16px;background:linear-gradient(#191f29,#10141c);margin:18px 0;overflow-wrap:anywhere}
p,form,label{color:#c7ceda}input,select,button{font:inherit;border:1px solid #424958;background:#090c12;color:white;padding:11px;border-radius:9px}
label{display:block;margin-bottom:12px}input:not([type=checkbox]),select{display:block;width:100%;margin-top:5px}
button{background:linear-gradient(115deg,#ffd338,#ffa909);color:#120f06;font-weight:750;cursor:pointer}
.alt{background:#232a36;color:white}button:disabled{opacity:.5}article{border-top:1px solid #333a47;padding:16px 0}
output{font:bold 22px monospace;display:block;margin:12px 0}#notice{color:#ffb48c}
body{max-width:820px;background:radial-gradient(ellipse at 20% 0,#211c1080,transparent 420px),#090b10;min-height:100vh;color-scheme:dark}
.brand{display:flex;align-items:center;gap:11px;font-weight:850;line-height:1.25}
.brand:before{content:"P";display:grid;place-items:center;width:42px;height:42px;background:linear-gradient(135deg,#ffdc52,#f5a800);color:#100e08;border-radius:11px;font-size:26px}
.brand small{display:block;font-size:11px;margin-top:3px}
a{text-underline-offset:4px}button,a,summary{touch-action:manipulation}
header a,summary{cursor:pointer;font-weight:650;font-size:14px;color:#ffcb36}
summary{padding:12px 0}section{padding:clamp(14px,4vw,24px)}
.account{background:none;border:0;padding:4px 0}
.account header{border:0;padding:0}.account h1{font-size:clamp(24px,6vw,32px);margin:0}
.account p{margin:3px 0 0;font-size:14px}
.account button{padding:9px 14px;font-size:14px}
h2{display:flex;align-items:center;gap:10px;font-size:19px}
h2:before{content:"";background:#ffc322;width:4px;height:18px;border-radius:3px}
#live,.pill{font-size:11px;letter-spacing:.07em;text-transform:uppercase;border-radius:7px;padding:5px 9px;color:#66e8ac;background:#103027;font-weight:750}
#live{margin-left:auto}#live.wait,.due,.waiting{color:#ffcd55;background:#352a12}
article{display:block;padding:14px 0 0}article+article{margin-top:18px}
.line{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.plate{font:bold 19px ui-monospace,monospace;color:#ffcd3b;letter-spacing:.04em}
.sub,.stamp{color:#aeb9ca;font-size:14px}
.facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:17px 0;font-variant-numeric:tabular-nums}
.fact{display:grid;gap:4px}.fact strong{font-size:16px}
.charge{background:#090d14;border:1px solid #343945;border-radius:11px;padding:15px;margin:12px 0}
.charge strong{display:block;font-size:30px;color:#ffcf46;line-height:1.3}
.pay{width:100%;margin:4px 0 8px;min-height:50px}
.empty{margin:0;padding:14px 0 2px;border-top:1px solid #303747}
#notice:empty{display:none}#notice{padding:12px;border:1px solid #805438;border-radius:9px}
#notice.success{color:#66e8ac;border-color:#215238}
.receipt{padding-top:16px}.receipt .facts{margin:12px 0 0}
.receipt .plate{font-size:16px}.receipt .line strong{font-size:18px}
.receipt .sub{margin:6px 0 0}.receipt .fact strong{font-size:14px}
@media(max-width:420px){body{padding:16px 12px}.brand{font-size:14px}.facts{gap:10px}.stamp,.sub{font-size:13px}}
</style>
{% set token %}<input type="hidden" name="csrf_token" value="{{csrf}}">{% endset %}
{% set cars %}<label>Vehicle<select name="vehicle">{% for v in vehicles %}<option>{{v}}</option>{% endfor %}</select></label>{% endset %}
{% if demo %}<header><div class="brand"><div>SMART PARKING<small>QUICK DEMO</small></div></div><a href="/">Switch car</a></header>{% else %}
<header><div class="brand"><div>SMART PARKING<small>{{"ADMIN" if admin else "DRIVER PORTAL"}}</small></div></div><a href="{{'/admin' if admin else '/my-parking'}}">{{'Dashboard' if admin else 'Guest access'}}</a></header>{% endif %}
{% if error %}<section role="alert"><p>{{error}}</p><a href="{{'/admin/drivers' if admin else '/drivers'}}">Go back</a></section>
{% elif admin %}
<section><h1>Verify a vehicle</h1><p>Check proof of vehicle ownership in person. A plate or pairing code alone is insufficient. Changes apply to future visits only.</p>
<form method="post">{{token}}<label>Driver username<input name="username" required></label>{{cars}}
<label>Private pairing code<input name="code" autocomplete="off" required maxlength="10"></label>
<label><input type="checkbox" name="verified" value="1" required> I verified the driver and vehicle.</label>
<button name="action" value="approve">Approve link</button></form></section>
<section><h2>Current links</h2>{% for l in links %}<article><strong>{{l.vehicle_id}} · {{l.username}}</strong>
<form method="post">{{token}}<input type="hidden" name="vehicle" value="{{l.vehicle_id}}"><input type="hidden" name="link" value="{{l.id}}">
<label><input type="checkbox" required name="verified" value="1"> Confirm unlink for {{l.vehicle_id}}</label>
<button class="alt" name="action" value="revoke">Unlink</button></form></article>{% else %}No vehicles linked.{% endfor %}</section>
{% elif user %}
<section class="account"><header><div><h1>{{links[0].vehicle_id if demo and links else user.username}}</h1><p>{{user.username if demo else "Linked vehicles · " ~ (links|map(attribute='vehicle_id')|join(', ') or 'None yet')}}</p></div><form method="post" action="/drivers/logout">{{token}}<button class="alt">Sign out</button></form></header>

{% if not demo %}<details {{'open' if not links or user.requested else ''}}><summary>Link a vehicle before entry</summary>
<p>Only visits starting after approval appear here. For an existing guest visit, use Guest access.</p>
<form method="post" action="/drivers/request">{{token}}{{cars}}<button>Get pairing code</button></form>
{% if user.requested and user.deadline>now %}<div id="pair"><output>{{user.requested}} · {{user.pair_code}}</output>
Show this code privately to the administrator with your username and proof of vehicle ownership within 10 minutes. Refresh after approval.</div>
<script>setTimeout(()=>document.getElementById('pair').remove(),{{((user.deadline-now)*1000)|int}})</script>{% endif %}
</details>{% endif %}</section>
<div id="notice" role="status"></div>
<section><h2>Current visits <span id="live" class="wait">Checking</span></h2><div id="current">Checking visits…</div></section>
<section id="parking-alerts" data-guest="0" data-csrf="{{csrf}}" style="background:#131821;border:1px solid #343a46;border-radius:15px;padding:16px;margin:16px 0">
  <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
    <strong style="color:#ffcb36">Parking alerts</strong>
    <button type="button" disabled style="background:#ffcb36;color:#100e08;border:0;border-radius:9px;padding:11px 15px;font-weight:750;cursor:pointer">Enable alerts</button>
  </div>
  <p role="status" style="color:#bbc5d2;font-size:14px;margin:10px 0 0;line-height:1.5">Checking support…</p>
</section>
<script defer src="/parking-alerts.js"></script>
<section><h2>Recent history</h2><div id="past"></div></section>
<script>
const current=document.querySelector('#current'), past=document.querySelector('#past'), notice=document.querySelector('#notice');
const live=document.querySelector('#live');
function el(tag,style,text){
 const node=document.createElement(tag);
 node.className=style;
 if(text!=null)node.textContent=text;
 return node;
}
function fact(label,value){
 const box=el('div','fact');
 box.append(el('span','stamp',label),el('strong','',value));
 return box;
}
function ticket(v){
 const done=v.session_status==='COMPLETED', due=v.session_status==='PAYMENT_PENDING';
 const authorized=v.session_status==='EXIT_AUTHORIZED', free=v.parking_fee===0;
 const billed=v.billing_time && v.parking_fee!=null;
 const amount=billed?'RM '+Number(v.parking_fee).toFixed(2):'—';
 const mode=v.billing_mode==='demo'?'Demo':'Real-time';
 const row=el('article',done?'receipt':'ticket'), head=el('div','line');
 const bay=v.bay_number?'Bay '+String(v.bay_number).padStart(2,'0'):'Bay pending';
 head.append(el('span','plate',v.vehicle_id+' · '+bay));
 const phase=due?'Payment due':authorized?'Exit authorized':v.bay_number?'Parked':'Entering';
 if(done)head.append(el('strong','',amount));
 else head.append(el('span','pill '+(due?'due':!v.bay_number?'waiting':''),phase));
 row.append(head);
 const facts=el('div','facts');
 const stamp=(label,date)=>{
   if(!date)return;
   const [day,clock]=date.split(' ');
   const cell=fact(label,clock||date);
   if(clock)cell.append(el('span','stamp',day));
   facts.append(cell);
 };
 stamp('Entry',v.entry_time);
 if(done)stamp('Exit',v.exit_time);
 else if(billed)stamp('Billing stopped',v.billing_time);
 else facts.append(fact('Billing',mode));
 row.append(facts);
 const status=free?'Free':v.payment_status==='PAID'?'Paid':'Unpaid';
 const duration=mode+' billing'+(v.duration?' · '+v.duration:'');
 if(done){
   row.append(el('p','sub','Completed · '+status+' · '+duration));
   return row;
 }
 if(billed){
   const cost=el('div','charge');
   cost.append(el('span','stamp',due?'Fee due':status),el('strong','',amount),el('span','sub',duration));
   row.append(cost);
 }
 if(due){
   const btn=el('button','pay','Pay now (demo)');
   btn.onclick=()=>update(v.session_id);
   row.append(btn);
 }
 const message=due?'Simulated payment only. No money will be taken.':
   authorized?'Wait for the barrier to open fully before leaving.':
   !v.bay_number?'Your bay will appear once parking is confirmed.':'Your fee will appear after the exit scan.';
 row.append(el('div','sub',message));
 return row;
}
let busy=false,previous='',paidId=null;
async function update(sid){
 if(busy)return;
 busy=true;
 const buttons=current.querySelectorAll('button');
 if(sid)buttons.forEach(b=>b.disabled=true);
 try{
 const res=await fetch(sid?'/api/drivers/pay':'/api/drivers/visits',sid?{method:'POST',headers:{'X-CSRF-Token':{{csrf|tojson}}},body:new URLSearchParams({session_id:sid})}:{cache:'no-store'});
 if(res.status===401){location.replace('/drivers');return}
 const data=await res.json();
 if(!res.ok)throw Error(data.error||'Unable to refresh.');
 if(sid){paidId=sid;previous='';return}
 live.textContent='● Live';live.className='';
 const key=JSON.stringify(data);
 if(key===previous)return;
 const active=data.visits.filter(v=>v.session_status!=='COMPLETED');
 const history=data.visits.filter(v=>v.session_status==='COMPLETED');
 if(!active.some(v=>v.session_id===paidId && v.session_status==='EXIT_AUTHORIZED'))paidId=null;
 notice.className=paidId?'success':'';
 notice.textContent=paidId?'Payment confirmed.':'';
 current.replaceChildren(...active.map(ticket));
 past.replaceChildren(...history.map(ticket));
 if(!active.length)current.append(el('p','empty',history.length?'No open visits. Thank you for parking with us!':'No open visits. Your visit will appear after entry.'));
 if(!history.length)past.append(el('p','empty','Completed visits will appear here.'));
 previous=key;
 }catch(e){
 live.textContent='Retrying';live.className='wait';notice.className='';
 notice.textContent=e.message;
 if(!sid){previous='';current.textContent='Checking your visit…';past.replaceChildren()}
 }finally{
 busy=false;
 if(sid){buttons.forEach(b=>b.disabled=false);update()}
 }
}
update();setInterval(()=>update(),3000);
window.onpageshow=e=>{if(e.persisted)location.reload()};
</script>
{% else %}
<section><small>DRIVER PORTAL</small><h1>Driver account</h1>
<p>Link a vehicle once to see future visits and pay at the exit. Guests can still use a private PIN.</p>
<form method="post" action="/drivers/auth">{{token}}
<label>Username · 3–24 letters, digits or underscores<input required name="username" autocomplete="username" pattern="[A-Za-z0-9_]{3,24}"></label>
<label>Password · 4–20 characters for new accounts<input required type="password" name="password" minlength="4" autocomplete="current-password"></label>
<button name="action" value="login">Sign in</button> <button class="alt" name="action" value="register">Register</button>
</form></section>{% endif %}</html>"""
