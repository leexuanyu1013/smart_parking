"""One-window Windows demo. Only the Waitress child gets the invitation."""
import ctypes
import http.client
import hmac
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
LINK = re.compile(r"(?<!\S)https://[a-z0-9-]+\.trycloudflare\.com/?(?=\s|$)", re.I)
LOCAL = "127.0.0.1"


class LaunchError(Exception):
    pass


class WindowsJob:
    """Windows closes this non-inherited handle even when the console is closed."""

    def __init__(self):
        from ctypes import wintypes as w

        class Limits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", w.DWORD), ("minimum", ctypes.c_size_t), ("maximum", ctypes.c_size_t),
                ("active", w.DWORD), ("affinity", ctypes.c_size_t),
                ("priority", w.DWORD), ("scheduling", w.DWORD),
            ]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Limits), ("io", ctypes.c_uint64 * 6),
                        ("memory", ctypes.c_size_t * 4)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        def api(name, result, *args):
            fn = getattr(kernel, name)
            fn.argtypes, fn.restype = args, result
            return fn

        self.assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
        self.open_process = api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.release = api("CloseHandle", w.BOOL, w.HANDLE)
        create = api("CreateJobObjectW", w.HANDLE, ctypes.c_void_p, w.LPCWSTR)
        configure = api("SetInformationJobObject", w.BOOL, w.HANDLE, w.INT, ctypes.c_void_p, w.DWORD)
        self.handle = create(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not configure(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def add(self, process):
        handle = self.open_process(0x0101, False, process.pid)  # SET_QUOTA | TERMINATE
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.assign(self.handle, handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.release(handle)

    def close(self):
        self.release(self.handle)


def check_port(raw):
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise LaunchError("PORT must be between 1 and 65535.")
    port = int(raw)
    with socket.socket() as sock:
        try:
            sock.bind((LOCAL, port))
        except OSError as exc:
            raise LaunchError(f"Port {port} unavailable. Stop the previous server first.") from exc
    return port


def server_command():
    if (ROOT / "start.ps1").is_file():
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        # Wait for job assignment before PowerShell can start its Python child.
        script = ("if ([Console]::ReadLine() -ne 'run') { exit 1 }; "
                  "& .\\start.ps1 -Tunnel; exit $LASTEXITCODE")
        return [str(shell), "-NoProfile", "-NonInteractive", "-Command", script]
    if not all(os.environ.get(k, "").strip() for k in ("ADMIN_PASSWORD", "FLASK_SECRET_KEY")):
        raise LaunchError("Missing start.ps1. Set ADMIN_PASSWORD and FLASK_SECRET_KEY locally.")
    return [sys.executable, "-u", "serve_waitress.py"]


def ready(port, key, cookie="__Host-parking-demo"):
    conn = http.client.HTTPConnection(LOCAL, port, timeout=1)
    try:
        conn.request("GET", "/api/status")
        if conn.getresponse().status != 403:
            return False
        conn.close()
        conn.request("GET", "/api/status", headers={"Cookie": cookie + "=" + key})
        response = conn.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(8192))
        return isinstance(data, dict) and isinstance(data.get("bays"), list) and len(data["bays"]) == 4
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def read_tunnel(stream, events):
    # Drain stderr continuously, without storing raw diagnostic logs or URLs on disk.
    announced = connected = False
    for line in stream:
        match = LINK.search(line)
        if match and not announced:
            events.put(match.group().rstrip("/"))
            announced = True
        if "registered tunnel connection" in line.lower() and not connected:
            events.put("connected")
            connected = True


def check_children(children):
    for name, child in children.items():
        code = child.poll()
        if code is not None:
            raise LaunchError(f"{name} exited (code {code}). Check startup settings and network.")


def tunnel_url(events, children, timeout=90):
    deadline = time.monotonic() + timeout
    link, connected = None, False
    while time.monotonic() < deadline:
        check_children(children)
        try:
            event = events.get(timeout=0.25)
        except queue.Empty:
            continue
        if event == "connected":
            connected = True
        else:
            link = event
        if link and connected:
            return link
    raise LaunchError("Cloudflare did not register. Check Internet, cloudflared version and config.yaml.")


NGROK = re.compile(r"https://[a-z0-9-]+\.ngrok-free\.(?:app|dev)/?", re.I)


def ngrok_url(name, origin):
    """Discover candidates by unique name. The HTTPS check verifies the actual server."""
    conn = http.client.HTTPConnection(LOCAL, 4040, timeout=1)
    try:
        conn.request("GET", "/api/endpoints")
        response = conn.getresponse()
        if response.status != 200:
            return None
        for item in json.loads(response.read(65536))["endpoints"]:
            if not isinstance(item, dict) or item.get("name") != name:
                continue
            url = item.get("url")
            if not isinstance(url, str) or not NGROK.fullmatch(url):
                continue
            upstream = item.get("upstream")
            if isinstance(upstream, dict):
                upstream = upstream.get("url")
            if upstream and (not isinstance(upstream, str) or upstream.rstrip("/") != origin):
                continue
            return url.rstrip("/")
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return None
    finally:
        conn.close()


def check_ngrok(name, origin, done, send, launch_id):
    url = None
    while not done.is_set():
        url = ngrok_url(name, origin)
        if url:
            break
        if done.wait(0.5):
            return
    while not done.is_set():
        status = phone_status(url, launch_id)
        if status == "ready":
            send("ready", "Verified", url)
        else:
            send("checking", status, "")
        if done.wait(30 if status == "ready" else 3):
            return


# Store-installed ngrok can reject assignment to a job after it starts.
# Gate child creation on successful supervision of a normal Python process.
# Use python.exe (even from pythonw) with redirected streams and no shell.
_AGENT_HELPER = """
import os, subprocess, sys, threading
if os.read(0, 1) != b'1':
    sys.exit(120)
try:
    agent = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
except OSError as exc:
    print('AGENT_START_ERROR_' + str(getattr(exc, 'winerror', None) or exc.errno), flush=True)
    sys.exit(121)
# The launching process owns the original agent handle, even for Store aliases.
# An EOF on the control pipe signals shutdown without reopening the agent by PID.
def stop_on_eof():
    try:
        os.read(0, 1)
    finally:
        if agent.poll() is None:
            agent.terminate()

threading.Thread(target=stop_on_eof, daemon=True).start()
sys.exit(agent.wait())
"""


def launch_agent(job, cmd, env, hidden):
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    helper = subprocess.Popen(
        [str(python), "-I", "-c", _AGENT_HELPER, *cmd],
        cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **hidden)
    try:
        job.add(helper)
        helper.stdin.write("1")
        helper.stdin.flush()
        return helper
    except BaseException:
        helper.kill()
        helper.wait(timeout=5)
        helper.stdout.close()
        helper.stdin.close()
        raise


def close_tunnel(proxy, agent_job, reader):
    """Stop only this launch's tunnel. A blocked log reader must not hold Waitress open."""
    if agent_job is not None:
        try:
            if proxy is not None:
                try:
                    proxy.stdin.close()
                except OSError:
                    pass
                try:
                    proxy.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            agent_job.close()
    if proxy is None:
        return
    if proxy.poll() is None:
        proxy.kill()
    proxy.wait(timeout=3)
    if reader is not None and reader.is_alive():
        reader.join(timeout=0.25)
    # Closing a buffered stream while another thread is reading it can block.
    if proxy.stdout and (reader is None or not reader.is_alive()):
        proxy.stdout.close()


def read_and_close(fn, stream, sink):
    with stream:
        fn(stream, sink)


def drain_ngrok(stream, codes):
    """Keep only a public error code. Never display agent logs or credentials."""
    for line in stream:
        match = re.search(r"\b(?:ERR_NGROK_|AGENT_START_ERROR_)[0-9]{1,10}\b", line)
        if match and not codes:
            codes.append(match.group())


def supervise_phone(job, app, tunnel, ngrok, port, key, stop, notify, switches, hidden):
    """One active child and private event queue per attempt. Never reuse stale events."""
    origin = f"http://{LOCAL}:{port}"
    env = {k: v for k, v in os.environ.items() if k.upper() not in
           {"PARKING_WIFI", "ESP_KEY", "ADMIN_PASSWORD", "FLASK_SECRET_KEY", "BLYNK_TOKEN", "PARKING_LAUNCH_INVITE",
            "PARKING_LAPTOP_KEY", "NGROK_AUTHTOKEN", "NGROK_API_KEY"}}
    provider = "ngrok" if ngrok else "Cloudflare"
    reason = "" if ngrok else "ngrok not found. "
    while True:
        agent_job = None
        codes = []
        reader = None
        detail = "No matching endpoint on port 4040"
        notify("provider", provider, "")
        notify("fallback", reason.strip(), "")
        notify("checking", reason + "Connecting…", "")
        if stop():
            return
        proxy = None
        done = threading.Event()
        updates = queue.Queue()
        def send(kind, message, link, target=updates):
            target.put((kind, message, link))
        failure = None
        requested = None
        try:
            if provider == "ngrok":
                if not ngrok:
                    raise LaunchError("ngrok not found.")
                name = "parking-" + secrets.token_hex(10)
                cmd = [*ngrok, "http", origin, "--name", name, "--inspect=false"]
            else:
                if not tunnel:
                    raise LaunchError("Cloudflare not found.")
                cmd = [*tunnel, "tunnel", "--no-autoupdate", "--url", origin]
            if provider == "ngrok" and isinstance(job, WindowsJob):
                # Switching providers must stop the agent tree without closing Waitress.
                agent_job = WindowsJob()
                proxy = launch_agent(agent_job, cmd, env, hidden)
            else:
                proxy = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, encoding="utf-8", errors="replace", **hidden)
                job.add(proxy)
            if provider == "ngrok":
                if proxy.stdout:
                    reader = threading.Thread(target=read_and_close, args=(drain_ngrok, proxy.stdout, codes), daemon=True)
                    reader.start()
                launch_id = hmac.digest(key.encode(), b"parking-origin-v1", "sha256").hex()
                threading.Thread(target=check_ngrok, args=(name, origin, done, send, launch_id),
                                 daemon=True).start()
            else:
                events = queue.Queue()
                reader = threading.Thread(target=read_and_close, args=(read_tunnel, proxy.stdout, events), daemon=True)
                reader.start()
                threading.Thread(target=monitor_phone, args=(events, {"Cloudflare": proxy}, key, done, send),
                                 daemon=True).start()
            last_good = time.monotonic()
            while not stop():
                if app.poll() is not None:
                    return
                if not switches.empty():
                    requested = switches.get_nowait()
                    break
                if proxy.poll() is not None:
                    if reader:
                        reader.join(timeout=0.3)
                    code = codes[0] if codes else f"exit {proxy.returncode}"
                    failure = f"{provider} stopped ({code})."
                    break
                if provider == "ngrok" and time.monotonic() - last_good > 45:
                    failure = f"ngrok timed out. {detail}."
                    break
                try:
                    kind, msg, link = updates.get(timeout=0.2)
                except queue.Empty:
                    continue
                if provider == "ngrok" and kind == "checking":
                    detail = msg
                if provider == "ngrok" and kind == "ready":
                    last_good = time.monotonic()
                    link += "/?invite=" + key
                notify(kind, msg, link)
            else:
                return
        except (OSError, LaunchError) as exc:
            stage = "process setup" if proxy is not None else "startup"
            code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
            failure = str(exc) if isinstance(exc, LaunchError) else f"{provider} {stage} failed ({code})."
        finally:
            done.set()
            close_tunnel(proxy, agent_job, reader)
        if requested:
            provider, reason = requested, ""
        elif provider == "ngrok" and tunnel:
            provider, reason = "Cloudflare", failure + " "
        else:
            notify("offline", failure + " Laptop access remains available.", "")
            while not stop() and app.poll() is None:
                try:
                    provider = switches.get(timeout=0.25)
                    reason = ""
                    break
                except queue.Empty:
                    pass
            else:
                return


def phone_status(url, launch_id=None):
    """Probe the guarded route without sending either private invitation."""
    if not (LINK.fullmatch(url) or NGROK.fullmatch(url)):
        return "Invalid tunnel hostname"
    conn = http.client.HTTPSConnection(url.removeprefix("https://").rstrip("/"), timeout=5)
    try:
        headers = {"Cache-Control": "no-cache"}
        if NGROK.fullmatch(url):
            headers["ngrok-skip-browser-warning"] = "1"
        conn.request("GET", "/api/status", headers=headers)
        response = conn.getresponse()
        if response.status == 403 and b"full private link" in response.read(512):
            if NGROK.fullmatch(url) and (not launch_id or response.getheader("X-Parking-Launch") != launch_id):
                return "Parking server identity mismatch"
            return "ready"
        return f"Unexpected HTTP response ({response.status})"
    except socket.gaierror:
        return "DNS lookup failed"
    except (OSError, http.client.HTTPException):
        return "HTTPS connection failed"
    finally:
        conn.close()


def monitor_phone(events, children, key, done, notify=None):
    """Verify without transmitting the invitation. Keep checking in panel mode."""
    def report(state, message, link=""):
        if notify:
            notify(state, message, link)
        else:
            print(message)
            if link:
                print(link)

    try:
        url = tunnel_url(events, children)
    except LaunchError as exc:
        if not done.is_set():
            report("offline", f"{exc} Laptop access remains available.")
        return
    if done.is_set() or not LINK.fullmatch(url):
        return
    invite = url + "/?invite=" + key
    if notify:
        report("verifying", "Scan now. Checking the phone link in the background.", invite)
    unexpected = False
    attempts = 0
    while not done.is_set():
        status = phone_status(url)
        if done.is_set():
            return
        attempts += 1
        if status == "ready":
            unexpected = False
            report("ready", "[PHONE READY] Private HTTPS link. Open once per phone browser.", invite)
            attempts = 0
        elif notify:
            if status.startswith("Unexpected HTTP"):
                unexpected = True
            if unexpected:
                report("checking", "Unexpected website response. Waiting for verification.")
            else:
                reason = "Laptop DNS pending" if status == "DNS lookup failed" else "HTTPS pending"
                progress = f"Check {attempts}/20" if attempts < 20 else "Still checking"
                report("verifying", f"{reason}. {progress}. Try scanning on mobile data.", invite)
            if attempts < 20:
                if done.wait(3):
                    return
                continue
        elif attempts >= 20:
            if status == "DNS lookup failed":
                report("unverified", "[PHONE UNVERIFIED] Try mobile data with Wi-Fi off. Laptop access remains available.", invite)
            else:
                report("offline", f"{status}. Laptop access remains available.")
        else:
            if attempts in (1, 6, 12):
                report("checking", f"{status}. Retrying in the background.")
            if done.wait(3):
                return
            continue
        if not notify or done.wait(20):
            return


def sensor_status(port, key):
    conn = http.client.HTTPConnection(LOCAL, port, timeout=1)
    try:
        conn.request("GET", "/api/status", headers={"Cookie": "parking-local-access=" + key})
        response = conn.getresponse()
        if response.status == 200:
            return json.loads(response.read(8192)).get("serial_status", "Unavailable")
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return "Unavailable"


def run(job, server, tunnel, port, open_browser, stop, notify=None, switches=None, hardware=None):
    key = secrets.token_urlsafe(32)
    laptop_key = secrets.token_urlsafe(32)
    done = threading.Event()
    children = {}
    try:
        with socket.socket() as sock:
            sock.bind((LOCAL, 0))
            laptop_port = sock.getsockname()[1]
            if laptop_port == port:
                with socket.socket() as alternate:
                    alternate.bind((LOCAL, 0))
                    laptop_port = alternate.getsockname()[1]
        env = dict(os.environ, PARKING_LAPTOP_KEY=laptop_key, PARKING_LAPTOP_PORT=str(laptop_port), PARKING_LAUNCH_INVITE=key, HOST=LOCAL, PORT=str(port),
                   TRUST_PROXY="1", COOKIE_SECURE="1", USE_HTTPS="0", PYTHONUNBUFFERED="1")
        env.pop("NGROK_AUTHTOKEN", None)
        env.pop("NGROK_API_KEY", None)
        hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if notify and os.name == "nt" else {}
        env.pop("PARKING_DEVICE", None)
        env.pop("PARKING_WIFI", None)
        wifi = hardware and hardware[0] == "wifi"
        if wifi:
            env["PARKING_WIFI"] = json.dumps(hardware[1:])
        elif hardware:
            env["PARKING_DEVICE"] = json.dumps(hardware)
        print("Starting Waitress in hardware mode..." if hardware else "[1/2] Starting Waitress in simulation mode...")
        app = children["Parking server"] = subprocess.Popen(
            server, cwd=ROOT, stdin=subprocess.PIPE, env=env,
            stdout=subprocess.DEVNULL if hidden else None,
            stderr=subprocess.DEVNULL if hidden else None, **hidden)
        job.add(app)
        if "-Command" in server:
            app.stdin.write(b"run\r\n")
        app.stdin.close()
        deadline = time.monotonic() + 60
        while not (((hardware and not wifi) or ready(port, key)) and ready(laptop_port, laptop_key, "parking-local-access")):
            if stop():
                return
            if hardware and app.poll() is not None:
                if wifi:
                    raise LaunchError("Check the laptop IPv4 address, port 5051 and startup settings.")
                raise LaunchError("Hardware startup failed. Check port, close Serial Monitor and verify server settings.")
            check_children(children)
            if time.monotonic() >= deadline:
                raise LaunchError("Waitress did not pass the private access check. Tunnel was not started.")
            time.sleep(0.25)

        local_link = f"http://{LOCAL}:{laptop_port}/?invite={laptop_key}"
        print("[LAPTOP READY] Private local link. Do not share or screenshot it.")
        if stop():
            return
        if notify:
            notify("laptop", "Waitress ready", local_link)
        else:
            print(local_link)
        print("Keep this window open. Press Q here to stop both services.")
        try:
            open_browser(local_link)
        except OSError:
            print("Browser did not open. Copy the full laptop link above.")
        if wifi:
            if sensor_status(laptop_port, laptop_key) in ("Simulation", "Unavailable"):
                raise LaunchError("Wi-Fi mode unavailable. Verify start.ps1 preserves the launcher environment.")
            def monitor_device():
                while not done.is_set():
                    status = sensor_status(laptop_port, laptop_key)
                    if notify:
                        notify("wifi", status, f"http://{hardware[1]}:5051/esp")
                    done.wait(1)
            threading.Thread(target=monitor_device, daemon=True).start()
        elif hardware:
            while not stop():
                check_children(children)
                status = sensor_status(laptop_port, laptop_key)
                detail = f"{hardware[0]} · {hardware[1]} baud · IR " + ("HIGH" if hardware[2] else "LOW")
                if status == "Disconnected":
                    detail += " · Reconnect and restart."
                if notify:
                    notify("sensor", status, detail)
                time.sleep(0.6)
            return
        if switches is not None and notify:
            path = os.getenv("NGROK_EXE") or shutil.which("ngrok.exe")
            if not path and os.getenv("LOCALAPPDATA"):
                path = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WindowsApps/ngrok.exe"
            ngrok = [os.path.abspath(path)] if path and Path(path).is_file() else None
            supervise_phone(job, app, tunnel, ngrok, port, key, stop, notify, switches, hidden)
            check_children({"Parking server": app})
            return
        try:
            if not tunnel:
                raise LaunchError("cloudflared.exe was not found.")
            print("[2/2] Connecting Cloudflare Quick Tunnel...")
            public_env = {k: v for k, v in os.environ.items() if k.upper() not in
                          {"PARKING_WIFI", "ESP_KEY", "ADMIN_PASSWORD", "FLASK_SECRET_KEY", "BLYNK_TOKEN", "PARKING_LAUNCH_INVITE", "PARKING_LAPTOP_KEY", "NGROK_AUTHTOKEN", "NGROK_API_KEY"}}
            proxy = children["Cloudflare"] = subprocess.Popen(
                [*tunnel, "tunnel", "--no-autoupdate", "--url", f"http://{LOCAL}:{port}"],
                cwd=ROOT, env=public_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **hidden)
            job.add(proxy)
            events = queue.Queue()
            threading.Thread(target=read_tunnel, args=(proxy.stdout, events), daemon=True).start()
            threading.Thread(target=monitor_phone, args=(events, children.copy(), key, done, notify),
                             daemon=True).start()
        except (LaunchError, OSError) as exc:
            if notify:
                notify("offline", str(exc), "")
            print("[PHONE]", exc, "Laptop access remains available.")
        while not stop():
            check_children({"Parking server": app})
            if "Cloudflare" in children and children["Cloudflare"].poll() is not None:
                done.set()
                if notify:
                    notify("disconnected", "Cloudflare stopped.", "")
                print("[PHONE] Cloudflare stopped. Laptop access remains available.")
                children.pop("Cloudflare").stdout.close()
            time.sleep(0.25)
    finally:
        done.set()
        job.close()
        for child in reversed(list(children.values())):
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            if child.stdout:
                child.stdout.close()


def start(stop, notify=None, switches=None, hardware=None):
    if os.name != "nt":
        raise LaunchError("Use launch.cmd on Windows.")
    path = os.environ.get("CLOUDFLARED_EXE") or shutil.which("cloudflared.exe")
    tunnel = [str(Path(path).resolve())] if path and Path(path).is_file() else None
    port = check_port(os.getenv("PORT", "5000"))
    server = server_command()
    run(WindowsJob(), server, tunnel, port, os.startfile, stop, notify, switches, hardware)


def main():
    if os.name != "nt":
        raise LaunchError("Use launch.cmd on Windows.")
    import msvcrt
    start(lambda: msvcrt.kbhit() and msvcrt.getwch().lower() == "q")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (LaunchError, OSError, subprocess.SubprocessError) as exc:
        print("[ERROR]", exc)
        sys.exit(1)
