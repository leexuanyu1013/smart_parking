import os
from threading import Thread
from waitress import serve, create_server
import parking_system


def configure_demo_access(app, key, laptop_key=None):
    """Require a fresh per-run invitation before reaching any demo route."""
    import hmac
    from flask import make_response, redirect, request

    from flask.sessions import SecureCookieSessionInterface

    # Only our loopback WSGI adapter can set this flag. Never trust a Host or
    # forwarded header to decide whether to relax the secure cookie setting.
    # Public, per-launch identifier. Never accepted as an access credential.
    launch_id = hmac.digest(key.encode(), b"parking-origin-v1", "sha256").hex()

    class DemoSessions(SecureCookieSessionInterface):
        def get_cookie_secure(self, app):
            return False if request.environ.get("parking.laptop") else super().get_cookie_secure(app)

        def get_cookie_name(self, app):
            return "parking-local-session" if request.environ.get("parking.laptop") else super().get_cookie_name(app)

    if laptop_key:
        app.session_interface = DemoSessions()

    @app.before_request
    def check_invitation():
        local = bool(laptop_key and request.environ.get("parking.laptop"))
        cookie = "parking-local-access" if local else "__Host-parking-demo"
        expected = laptop_key if local else key
        if request.path == "/" and request.method == "GET" and "invite" in request.args:
            if hmac.compare_digest(request.args["invite"].encode(), expected.encode()):
                response = redirect("/", code=303)
                response.set_cookie(cookie, expected, secure=not local, httponly=True, samesite="Lax", path="/")
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["Cache-Control"] = "no-store"
                return response
        if not hmac.compare_digest(request.cookies.get(cookie, "").encode(), expected.encode()):
            if request.path == "/parking-app" and request.method == "GET":
                # An installed app may have separate cookies. Validate the same invitation
                # through the original entry point. Never embed it in the manifest.
                response = make_response("""<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
                <body style="background:#090b10;color:white;font:17px system-ui;margin:32px">
                <h2 style="color:#ffc329">Smart Parking</h2>
                <p>Paste the latest private phone link from the control panel to open this app.</p>
                <input type="password" aria-label="Private phone link" autocomplete="off" style="width:100%;padding:10px">
                <button style="background:#ffc329;padding:12px;margin-top:16px;border-radius:8px">Open parking</button>
                <script>document.querySelector('button').onclick=()=>{
                try{
                  const u=new URL(document.querySelector('input').value.trim());
                  const key=u.searchParams.get('invite');
                  if(u.origin===location.origin && u.pathname==='/' && key){
                    location.replace('/?invite='+encodeURIComponent(key));return;
                  }
                }catch{}
                document.querySelector('p').textContent='Check the link. If the domain changed, install from the new site.';
                }</script>""")
                response.headers["Cache-Control"]="no-store"
                return response
            response = make_response("Open the full private link shown in the parking launcher.", 403)
            if not local and request.path == "/api/status":
                response.headers["X-Parking-Launch"] = launch_id
            response.headers["Cache-Control"] = "no-store"
            return response


def laptop_app(environ, start_response):
    # This listener is separate from the port passed to cloudflared.
    environ["parking.laptop"] = True
    return parking_system.app(environ, start_response)


def configure_device(raw):
    import json
    import re
    port, speed, level = json.loads(raw)
    if (not re.fullmatch(r"COM[1-9][0-9]*", port) or speed not in (115200, 9600, 19200, 38400, 57600)
            or level not in (0, 1)):
        raise ValueError("Invalid hardware configuration")
    parking_system.SERIAL_PORT = port
    parking_system.BAUD_RATE = speed
    parking_system.IR_ACTIVE_LEVEL = level
    parking_system.USE_SERIAL = True
    parking_system.DB_FILE = os.path.join(parking_system.BASE_DIR, "parking_hardware.db")
    parking_system.state["hw_synced"] = False


def main():
    host = os.getenv("HOST", parking_system.FLASK_HOST)
    port = int(os.getenv("PORT", "5000"))
    threads = int(os.getenv("WAITRESS_THREADS", "8"))

    invite = os.environ.pop("PARKING_LAUNCH_INVITE", None)
    laptop_key = os.environ.pop("PARKING_LAPTOP_KEY", None)
    laptop_port = int(os.environ.pop("PARKING_LAPTOP_PORT", "0"))
    if invite is not None:
        if (len(invite) < 32 or host != "127.0.0.1" or parking_system.USE_SERIAL
                or not parking_system.app.config["SESSION_COOKIE_SECURE"]
                or not parking_system.ADMIN_PASSWORD or not os.getenv("FLASK_SECRET_KEY")):
            raise RuntimeError("Launcher requires loopback, secure cookies and admin secrets.")
        configure_demo_access(parking_system.app, invite, laptop_key)

    device = os.environ.pop("PARKING_DEVICE", None)
    wifi = os.environ.pop("PARKING_WIFI", None)
    if device or wifi is not None:
        if not invite or not laptop_key or len(laptop_key) < 32 or not laptop_port:
            raise RuntimeError("Hardware requires a private laptop session")
        if wifi is not None:
            import json
            import wifi_bridge
            ip, key = json.loads(wifi)
            if device or not wifi_bridge.private_ip(ip):
                raise RuntimeError("Select one private LAN adapter")
            parking_system.USE_WIFI = parking_system.USE_SERIAL = True
            parking_system.IR_ACTIVE_LEVEL = 1
            parking_system.state["hw_synced"] = False
            parking_system.DB_FILE = os.path.join(parking_system.BASE_DIR, "parking_hardware.db")
            bridge = create_server(wifi_bridge.device_app(parking_system, key), host=ip, port=5051,
                                   threads=2, max_request_body_size=128, channel_timeout=5)
        else:
            configure_device(device)
    if os.environ.pop("PARKING_QUICK_DEMO", "0") == "1":
        if not invite or not laptop_key:
            raise RuntimeError("Quick demo requires the private launcher")
        parking_system.driver_accounts.configure_demo(parking_system)
    started = parking_system.start_runtime()
    if wifi is not None:
        Thread(target=bridge.run, daemon=True, name="esp-http").start()
    if device:
        serve(laptop_app, host="127.0.0.1", port=laptop_port, threads=threads)
        return
    print(
        f"[WAITRESS] runtime_started={started} | "
        f"serving http://{host}:{port} (threads={threads})"
    )
    if invite and laptop_key:
        local = create_server(laptop_app, host="127.0.0.1", port=laptop_port, threads=threads)
        Thread(target=local.run, daemon=True).start()
    serve(parking_system.app, host=host, port=port, threads=threads)


if __name__ == "__main__":
    main()
