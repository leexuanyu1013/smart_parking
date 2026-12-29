"""Single ESP32, isolated from the browser app. HMAC authenticates but does not encrypt."""
import hmac
import ipaddress
import re
import secrets
import socket
import threading
import time
from functools import wraps

from flask import Flask, request, Response

PACKET = re.compile(rb"P:[01],[01],[01],[01],[01],[01],[0-4],[01],[01]")
KEY = re.compile(r"[0-9a-f]{64}")
bus = threading.RLock()


def local_ips():
    try:
        hosts = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []
    return sorted({host for host in hosts if private_ip(host)})


def private_ip(host):
    try:
        ip = ipaddress.IPv4Address(host)
        return any(ip in ipaddress.ip_network(block)
                   for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    except ValueError:
        return False


def serialized(view):
    """Prevent a new observation from overtaking a scan/payment DB transaction."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        import parking_system as p
        if not p.USE_WIFI:
            return view(*args, **kwargs)
        with bus:
            if p.serial_status() != "Synced":
                return {"error": "Waiting for fresh ESP32 data."}, 503
            return view(*args, **kwargs)
    return wrapped


def arm(record):
    record.update(wifi_until=time.monotonic() + 4, wifi_tries=0,
                  gate_cmd_accepted=False, ack_status="Waiting for ESP32")


def cancel(record):
    if record and not record.get("gate_cmd_accepted"):
        record.pop("wifi_until", None)
        record["ack_status"] = "Stopped - verify vehicle and reconcile"


ENTRY_FEEDBACK_SECONDS = 10


def observe_entry(state, record, lost):
    """Only the original command can qualify. Feedback never extends permission to send."""
    if lost:
        record.update(gate_cmd_accepted=False, ambiguous=True, candidate=None)
        record.pop("feedback_until", None)
        cancel(record)
        record["ack_status"] = "Sensor link interrupted · verify entry"
        return
    if record.get("gate_cmd_accepted") or "feedback_until" not in record:
        return
    now = time.monotonic()
    if now >= record["feedback_until"] or record.get("ambiguous"):
        record.pop("feedback_until")
        cancel(record)
        record["ack_status"] = "Opening unconfirmed · verify entry"
    elif state["gate_in"] and record.get("wifi_tries"):
        record.update(gate_cmd_accepted=True, ack_status="Controller reports open")
        record.pop("wifi_until", None)
        record.pop("feedback_until")
    elif not record.get("wifi_tries") and (
            not state["ir1"] or state["gate_in"] or state["bays"] != record["baseline_bays"]
            or now >= record.get("wifi_until", 0)):
        record.pop("feedback_until")
        cancel(record)
        record["ack_status"] = "No approval sent · verify entry"
    elif (not state["ir1"] or state["bays"] != record["baseline_bays"]
          or now >= record.get("wifi_until", 0) or record.get("wifi_tries", 0) >= 3):
        record.pop("wifi_until", None)
        record["ack_status"] = "Waiting for opening feedback · no further commands"


def observe(state, lost=False):
    """Called under the parking state lock, before bay assignment or exit completion."""
    for field, ir, gate in (("pending_entry", "ir1", "gate_in"),
                            ("exit_authorized", "ir2", "gate_out")):
        record = state[field]
        if not record:
            continue
        if field == "pending_entry":
            observe_entry(state, record, lost)
            continue
        if lost:
            record["gate_cmd_accepted"] = False
            cancel(record)
        elif record.get("wifi_until", 0) < time.monotonic():
            cancel(record)
        elif state[gate] and record.get("wifi_tries"):
            record.update(gate_cmd_accepted=True, ack_status="Controller reports open")
            record.pop("wifi_until", None)
        elif not state[ir] or state[gate] or (ir == "ir1" and all(state["bays"])):
            cancel(record)
    if (lost or not state["ir2"]) and state["pending_exit"]:
        state["pending_exit"]["wifi_present"] = False


def approvals(state):
    result = []
    for field, ir, gate, command in (("pending_entry", "ir1", "gate_in", "C:IN_OK"),
                                     ("exit_authorized", "ir2", "gate_out", "PAY:OK")):
        row = state[field]
        if not row or row.get("gate_cmd_accepted") or not state[ir] or state[gate]:
            continue
        if row.get("wifi_until", 0) <= time.monotonic() or row.get("wifi_tries", 0) >= 3:
            continue
        if ir == "ir1" and (all(state["bays"]) or row.get("ambiguous")):
            continue
        row["wifi_tries"] += 1
        row["ack_status"] = f"Sent {row['wifi_tries']}/3 · waiting for open"
        result.append(command)
    return "\n".join(result)


def device_app(p, key):
    if not KEY.fullmatch(key):
        raise ValueError("Expected a random 64-character lowercase hex device key")
    api = Flask("parking_device", static_folder=None)
    api.config["MAX_CONTENT_LENGTH"] = 128
    challenges = {}

    @api.get("/esp")
    def challenge():
        with bus:
            if len(challenges) >= 32:
                challenges.pop(next(iter(challenges)))
            nonce = secrets.token_hex(16)
            challenges[nonce] = time.monotonic() + 2
        return Response(nonce, mimetype="text/plain", headers={"Cache-Control": "no-store"})

    @api.post("/esp")
    def esp_link():
        raw = request.get_data()
        nonce = request.headers.get("X-Nonce", "")
        client = request.headers.get("X-Client", "")
        if not re.fullmatch("[a-f0-9]{32}", client) or not re.fullmatch("[a-f0-9]{32}", nonce):
            return "Forbidden", 403
        prefix = (nonce + ":" + client + ":").encode()
        def sign(data):
            return hmac.digest(key.encode(), data, "sha256").hex()
        if not hmac.compare_digest(request.headers.get("X-Signature", "").encode(),
                                   sign(b"request:" + prefix + raw).encode()):
            return "Forbidden", 403
        with bus:
            if challenges.pop(nonce, 0) <= time.monotonic():
                return "Expired", 409
            challenges.clear()  # One device. Reject reordered requests from earlier challenges.
            if not PACKET.fullmatch(raw):
                return "Invalid sensor packet", 400
            fields = raw[2:].split(b",")
            if fields[2:6].count(b"0") != int(fields[6]):
                return "Incorrect free count", 400
            if p.serial_status() in ("Stale", "Disconnected"):
                p.invalidate_sensors()
            p.parse_serial_line(raw.decode("ascii"))
            with p.lock:
                reply = approvals(p.state) if p.serial_status() == "Synced" else ""
                frame = p.lcd_frame() if p.serial_status() == "Synced" else "L:E"
            return Response(reply, mimetype="text/plain", headers={
                "X-LCD": frame,
                "X-LCD-Signature": sign(b"lcd:" + prefix + frame.encode()),
                "X-Signature": sign(b"reply:" + prefix + reply.encode()), "Cache-Control": "no-store"})
    return api
