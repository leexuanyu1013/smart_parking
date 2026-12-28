import os
from waitress import serve
import parking_system


def configure_demo_access(app, key):
    """Require a fresh per-run invitation before reaching any demo route."""
    import hmac
    from flask import make_response, redirect, request

    cookie = "__Host-parking-demo"

    @app.before_request
    def check_invitation():
        if request.path == "/" and request.method == "GET" and "invite" in request.args:
            if hmac.compare_digest(request.args["invite"].encode(), key.encode()):
                response = redirect("/", code=303)
                response.set_cookie(cookie, key, secure=True, httponly=True, samesite="Lax", path="/")
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["Cache-Control"] = "no-store"
                return response
        if not hmac.compare_digest(request.cookies.get(cookie, "").encode(), key.encode()):
            response = make_response("Open the full private link shown in the parking launcher.", 403)
            response.headers["Cache-Control"] = "no-store"
            return response


def main():
    host = os.getenv("HOST", parking_system.FLASK_HOST)
    port = int(os.getenv("PORT", "5000"))
    threads = int(os.getenv("WAITRESS_THREADS", "8"))

    invite = os.environ.pop("PARKING_LAUNCH_INVITE", None)
    if invite is not None:
        if (len(invite) < 32 or host != "127.0.0.1" or parking_system.USE_SERIAL
                or not parking_system.app.config["SESSION_COOKIE_SECURE"]
                or not parking_system.ADMIN_PASSWORD or not os.getenv("FLASK_SECRET_KEY")):
            raise RuntimeError("Launcher requires simulation, loopback, secure cookies and admin secrets.")
        configure_demo_access(parking_system.app, invite)

    started = parking_system.start_runtime()
    print(
        f"[WAITRESS] runtime_started={started} | "
        f"serving http://{host}:{port} (threads={threads})"
    )
    serve(parking_system.app, host=host, port=port, threads=threads)


if __name__ == "__main__":
    main()
