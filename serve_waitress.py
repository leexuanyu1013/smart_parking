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
            response = make_response("Open the full private link shown in the parking launcher.", 403)
            if not local and request.path == "/api/status":
                response.headers["X-Parking-Launch"] = launch_id
            response.headers["Cache-Control"] = "no-store"
            return response


def laptop_app(environ, start_response):
    # This listener is separate from the port passed to cloudflared.
    environ["parking.laptop"] = True
    return parking_system.app(environ, start_response)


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
            raise RuntimeError("Launcher requires simulation, loopback, secure cookies and admin secrets.")
        configure_demo_access(parking_system.app, invite, laptop_key)

    started = parking_system.start_runtime()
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
