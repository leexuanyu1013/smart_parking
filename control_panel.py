"""Local desktop interface for the Windows parking launcher."""
import os
import queue
import sys
import threading
import time

import qrcode
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QPushButton,
                                QVBoxLayout, QWidget, QDialog, QComboBox, QLineEdit, QCheckBox)

import launch_parking as launcher
import wifi_bridge

GOLD, GREEN, MUTED, RED = "#ffc329", "#52df9a", "#a5afbf", "#ff8888"
STYLE = """
QWidget { background:#0b0e13;color:#f4f6fa;font-size:14px }
QLabel { background:transparent }
QFrame#card { background:#131821;border:1px solid #2b323e;border-radius:16px }
QLabel#tag { color:#ffc329;font-weight:700;font-size:12px;letter-spacing:1px }
QLabel#title { font-weight:800;font-size:24px;letter-spacing:0.6px }
QLabel#sub { color:#a5afbf;font-size:13px }
QLabel#service { font-size:18px;font-weight:700 }
QLabel#badge { border:1px solid #755d29;background:#271f10;color:#ffd263;
               padding:6px 10px;border-radius:12px;font-size:11px;font-weight:700 }
QFrame#line { background:#303744;border:none }
QPushButton { background:#212834;border:1px solid #394453;border-radius:9px;
              color:#f6f7fa;font-weight:600;min-height:39px;padding:0 14px }
QPushButton:hover { background:#303b4b }
QPushButton:focus { border:1px solid #ffd45e }
QPushButton#primary { background:#ffc329;color:#14110a;border:none;font-weight:700 }
QPushButton#primary:hover { background:#ffd65a }
QPushButton#stop { background:#221719;border:1px solid #713536;color:#ffaba7 }
QPushButton#stop:hover { background:#472024 }
QPushButton:disabled,QPushButton#primary:disabled { background:#1e242d;color:#717c8c;border:none }
"""


def qr_pixmap(link, size=244):
    """Use whole pixels per module, four quiet modules and no external QR service."""
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    code.add_data(link)
    matrix = code.get_matrix()
    side = len(matrix)
    pixels = bytes(0 if dark else 255 for row in matrix for dark in row)
    image = QImage(pixels, side, side, side, QImage.Format_Grayscale8)
    return QPixmap.fromImage(image).scaledToWidth(side * (size // side), Qt.FastTransformation)


def brand():
    icon = QPixmap(52, 52)
    icon.fill(Qt.transparent)
    painter = QPainter(icon)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(GOLD))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(0, 0, 52, 52, 12, 12)
    painter.setPen(QColor("#111217"))
    font = QFont(QApplication.font())
    font.setPixelSize(34)
    font.setWeight(QFont.Black)
    painter.setFont(font)
    painter.drawText(icon.rect(), Qt.AlignCenter, "P")
    painter.end()
    return icon


def label(text, name=""):
    node = QLabel(text)
    node.setTextFormat(Qt.PlainText)
    node.setObjectName(name)
    return node


def button(text, action, name=""):
    node = QPushButton(text)
    node.setObjectName(name)
    node.clicked.connect(action)
    node.setCursor(Qt.PointingHandCursor)
    return node


def card(parent):
    frame = QFrame()
    frame.setObjectName("card")
    parent.addWidget(frame, 1)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(9)
    return layout


def service(layout, name):
    row = QHBoxLayout()
    title = label(name, "service")
    row.addWidget(title)
    row.addStretch()
    status = label("")
    row.addWidget(status)
    layout.addLayout(row)
    detail = label("", "sub")
    detail.setWordWrap(True)
    detail.setMinimumHeight(42)
    layout.addWidget(detail)
    return status, detail, title


def set_status(pair, value, color, detail):
    status, note, _ = pair
    status.setStyleSheet(f"color:{color};font-weight:700;font-size:12px")
    status.setText("●  " + value.upper())
    note.setText(detail)


class ModeDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Smart Parking | Operating mode")
        self.setStyleSheet(STYLE + "QComboBox {background:#161c25;color:white;padding:9px;border:1px solid #785f25;border-radius:6px}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        layout.addWidget(label("SMART PARKING   /   OPERATING MODE", "badge"))
        self.mode = QComboBox()
        self.mode.addItems(["Simulation", "Hardware · USB serial (laptop only)", "Hardware · Wi-Fi (ESP32)"])
        layout.addWidget(self.mode)
        self.quick = QCheckBox("Quick demo · one-tap drivers")
        self.quick.setStyleSheet("color:#ffca33;font-weight:700")
        layout.addWidget(self.quick)
        warning = label("Separate demo data. Anyone with the link can pay for any demo car. "
                        "Hardware gates still move. Finish all visits before switching.", "sub")
        warning.setWordWrap(True)
        warning.hide()
        self.quick.toggled.connect(warning.setVisible)
        layout.addWidget(warning)
        self.settings = QWidget()
        form = QVBoxLayout(self.settings)
        form.setContentsMargins(0, 0, 0, 0)
        self.port, self.speed, self.level = QComboBox(), QComboBox(), QComboBox()
        self.speed.addItems(["115200", "9600", "57600", "38400", "19200"])
        self.level.addItems(["Active HIGH", "Active LOW"])
        for name, box in [("ESP32 serial port", self.port), ("Baud rate", self.speed), ("IR detection", self.level)]:
            form.addWidget(label(name, "sub"))
            form.addWidget(box)
            if box is self.port:
                form.addWidget(button("Refresh ports", self.refresh))
        form.addWidget(label("Verify the port and secure the gates before starting."))
        layout.addWidget(self.settings)
        self.network = QWidget()
        grid = QVBoxLayout(self.network)
        grid.addWidget(label("Laptop hotspot IPv4 · ESP32 port 5051", "sub"))
        self.ip = QComboBox()
        self.ip.setEditable(True)
        grid.addWidget(self.ip)
        grid.addWidget(button("Refresh addresses", self.addresses))
        self.device_key = QLineEdit()
        self.device_key.setEchoMode(QLineEdit.Password)
        self.device_key.setPlaceholderText("Paste the 64-character ESP32 key")
        grid.addWidget(self.device_key)
        self.address = label("", "sub")
        grid.addWidget(self.address)
        grid.addWidget(label("Signed firmware required. Keep the gates secured."))
        layout.addWidget(self.network)
        self.go = button("Start server", self.accept, "primary")
        layout.addWidget(self.go)
        self.port.currentIndexChanged.connect(
            lambda: self.go.setEnabled(bool(self.port.currentData())))
        self.ip.currentTextChanged.connect(self.check_wifi)
        self.device_key.textChanged.connect(self.check_wifi)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def addresses(self):
        self.ip.clear()
        self.ip.addItems(wifi_bridge.local_ips())
        self.check_wifi()

    def check_wifi(self):
        if self.mode.currentIndex() == 2:
            ip = self.ip.currentText().strip()
            valid = wifi_bridge.private_ip(ip)
            self.address.setText(f"http://{ip}:5051/esp" if valid else "Enter your private laptop IPv4 address")
            self.go.setEnabled(valid and bool(wifi_bridge.KEY.fullmatch(self.device_key.text())))

    def refresh(self):
        wifi = self.mode.currentIndex() == 2
        self.network.setVisible(wifi)
        hardware = self.mode.currentIndex() == 1
        self.settings.setVisible(hardware)
        previous = self.port.currentData()
        self.port.clear()
        if hardware:
            try:
                from serial.tools.list_ports import comports
                devices = sorted(comports())
                if len(devices) > 1:
                    self.port.addItem("Select the ESP32 port")
                for item in devices:
                    self.port.addItem(f"{item.device} · {item.description}", item.device)
            except (ImportError, OSError):
                self.port.addItem("Cannot list ports — check pyserial and drivers")
            if not self.port.count():
                self.port.addItem("No ports detected — connect ESP32 and refresh")
            if previous and self.port.findData(previous) >= 0:
                self.port.setCurrentIndex(self.port.findData(previous))
        self.go.setEnabled(not hardware or bool(self.port.currentData()))
        if wifi:
            self.addresses()
        QTimer.singleShot(0, self.adjustSize)

    def selection(self):
        if self.mode.currentIndex() == 2:
            return ("wifi", self.ip.currentText().strip(), self.device_key.text())
        if self.mode.currentIndex():
            return self.port.currentData(), int(self.speed.currentText()), 1 - self.level.currentIndex()


class Panel(QWidget):
    def __init__(self, start=launcher.start, hardware=None):
        super().__init__()
        self.hardware = hardware
        self.wifi = bool(hardware and hardware[0] == "wifi")
        self.setWindowTitle("Smart Parking | Control Panel")
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(750)
        self.resize(808, 570)
        self.shutdown_error = False
        self.stop_event = threading.Event()
        self.events = queue.Queue()
        self.switches = queue.Queue()
        self.provider = "ngrok"
        self.fallback = ""
        self.local = self.phone = ""
        self.visible_code = True
        self.ended = self.disconnected = False
        self.started = time.monotonic()

        main = QVBoxLayout(self)
        main.setContentsMargins(24, 20, 24, 18)
        main.setSpacing(16)
        header = QHBoxLayout()
        logo = label("")
        logo.setPixmap(brand())
        self.setWindowIcon(QIcon(logo.pixmap()))
        header.addWidget(logo)
        header.addSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(label("SMART PARKING", "title"))
        titles.addWidget(label("CONTROL PANEL", "tag"))
        header.addLayout(titles)
        header.addStretch()
        self.switch_btn = button("Use Cloudflare", self.switch_provider)
        self.switch_btn.setEnabled(False)
        header.addWidget(self.switch_btn)
        header.addSpacing(6)
        if os.getenv("PARKING_QUICK_DEMO") == "1":
            self.setWindowTitle("Smart Parking | QUICK DEMO")
        header.addWidget(label("WI-FI" if self.wifi else "HARDWARE" if hardware else "SIMULATION", "badge"))
        main.addLayout(header)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        main.addLayout(columns, 1)
        left = card(columns)
        left.addWidget(label("SERVICE STATUS", "tag"))
        left.addSpacing(8)
        self.waitress = service(left, "Waitress")
        self.open_btn = button("Open laptop website", self.open_local, "primary")
        self.open_btn.setEnabled(False)
        left.addWidget(self.open_btn)
        left.addStretch()
        line = QFrame()
        line.setObjectName("line")
        line.setFixedHeight(1)
        left.addWidget(line)
        left.addStretch()
        self.cloudflare = service(left, "Phone tunnel")
        self.provider_label = self.cloudflare[2]
        self.copy_btn = button("Copy phone link", self.copy)
        self.copy_btn.setEnabled(False)
        left.addWidget(self.copy_btn)
        set_status(self.waitress, "Starting", GOLD, "Checking the local parking server…")
        set_status(self.cloudflare, "Waiting", MUTED, "Waiting for Waitress.")
        right = card(columns)
        row = QHBoxLayout()
        row.addWidget(label("HARDWARE CHECK" if hardware and not self.wifi else "PHONE ACCESS", "tag"))
        row.addStretch()
        self.toggle_btn = button("Hide QR", self.toggle)
        self.toggle_btn.setEnabled(False)
        row.addWidget(self.toggle_btn)
        right.addLayout(row)
        self.code = label("Waiting for a phone link…")
        self.code.setFixedSize(250, 250)
        self.code.setAlignment(Qt.AlignCenter)
        right.addWidget(self.code, 1, Qt.AlignCenter)
        self.draw_code()
        self.hint = label("Scan with your phone camera to open the website.", "sub")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setMinimumHeight(38)
        right.addWidget(self.hint)
        footer = QHBoxLayout()
        self.footer = label("Keep this window open during the demo.", "sub")
        self.footer.setWordWrap(True)
        footer.addWidget(self.footer, 1)
        self.stop_btn = button("Stop server", self.close, "stop")
        footer.addWidget(self.stop_btn)
        main.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(125)
        if self.wifi:
            self.sensor = service(left, "ESP32 · Wi-Fi")
            set_status(self.sensor, "Waiting", GOLD, f"http://{hardware[1]}:5051/esp")
        elif hardware:
            self.switch_btn.hide()
            self.copy_btn.hide()
            self.toggle_btn.hide()
            self.provider_label.setText("ESP32")
            self.hint.setText("Phone tunnels disabled in hardware mode.")
            self.code.setWordWrap(True)
            self.code.setText("Keep gates secured.\n\nWaiting for sensor data…")
            set_status(self.cloudflare, "Opening", GOLD, hardware[0])
        self.worker = threading.Thread(target=self.supervise, args=(start,), daemon=True)
        self.worker.start()

    def supervise(self, start):
        def send(kind, message, link):
            self.events.put((kind, message, link))
        try:
            if start is launcher.start:
                start(self.stop_event.is_set, send, self.switches, self.hardware)
            else:
                start(self.stop_event.is_set, send)
        except (launcher.LaunchError, OSError) as exc:
            send("error", str(exc), "")
        except Exception:
            send("error", "Run launch.cmd console to see startup diagnostics.", "")
        finally:
            send("ended", "", "")

    def switch_provider(self):
        other = "Cloudflare" if self.provider == "ngrok" else "ngrok"
        self.switch_btn.setEnabled(False)
        self.update_phone("checking", "Switching to " + other + "…", "")
        self.switches.put(other)

    def poll(self):
        while True:
            try:
                kind, message, link = self.events.get_nowait()
            except queue.Empty:
                break
            if self.stop_event.is_set() and kind not in ("ended", "error"):
                continue
            if kind == "ended":
                self.ended = True
                self.timer.stop()
                self.switch_btn.setEnabled(False)
                if self.stop_event.is_set() and not self.shutdown_error:
                    self.close()
                    return
                self.stop_btn.setEnabled(True)
                self.stop_btn.setText("Close")
            elif kind == "error":
                if self.stop_event.is_set():
                    self.shutdown_error = True
                    self.footer.setText("Shutdown could not be confirmed. Check the parking processes before restarting.")
                    return
                self.local = ""
                self.open_btn.setEnabled(False)
                set_status(self.waitress, "Stopped", RED, message)
                self.update_phone("disconnected", "Server stopped.", "")
                self.footer.setText("Close this window and relaunch after correcting the error.")
            elif kind == "wifi":
                set_status(self.sensor, message, GREEN if message == "Synced" else GOLD, link)
            elif kind == "sensor":
                self.code.setText({"Synced": "Sensor data received.\n\nVerify each bay and IR sensor on the dashboard before testing gates.",
                                   "Stale": "No recent readings. Gate commands blocked.",
                                   "Disconnected": "Check USB and restart the launcher."}.get(message, "Waiting for valid P: or S: packets…"))
                set_status(self.cloudflare, message, GREEN if message == "Synced" else GOLD, link)
            elif kind == "laptop":
                self.local = link
                self.open_btn.setEnabled(True)
                set_status(self.waitress, "Online", GREEN, "Laptop website ready. Local access works without Cloudflare.")
                if self.hardware and not self.wifi:
                    continue
                set_status(self.cloudflare, "Connecting", GOLD, "Checking the new HTTPS address…")
            elif kind == "fallback":
                self.fallback = message
            elif kind == "provider":
                self.provider = message
                self.provider_label.setText("ngrok Free" if message == "ngrok" else "Cloudflare")
                self.switch_btn.setText("Use Cloudflare" if message == "ngrok" else "Use ngrok")
                self.switch_btn.setEnabled(True)
                self.hint.setText("Scan with your phone. If ngrok asks, tap Visit Site."
                                  if message == "ngrok" else "Scan with your phone camera to open the website.")
                self.update_phone("checking", "Connecting…", "")
            elif not self.disconnected:
                self.update_phone(kind, message, link)
        if not self.ended and not self.stop_event.is_set():
            seconds = int(time.monotonic() - self.started)
            note = self.fallback or "Keep this window open."
            self.footer.setText(f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}   •   {note} Hide the QR before sharing your screen.")

    def update_phone(self, kind, message, link):
        self.disconnected = kind == "disconnected"
        if kind == "ready":
            set_status(self.cloudflare, "Ready", GREEN, "Private HTTPS link verified for this launch.")
        elif kind == "verifying":
            set_status(self.cloudflare, "Unverified", GOLD, message)
        elif kind == "unverified":
            set_status(self.cloudflare, "Unverified", GOLD, "Laptop DNS failed. Try scanning on mobile data with Wi-Fi off.")
        elif kind == "checking":
            set_status(self.cloudflare, "Retrying", GOLD, message)
        else:
            set_status(self.cloudflare, "Offline", RED, message)
        if self.phone != link:
            self.phone = link
            self.copy_btn.setEnabled(bool(link))
            self.toggle_btn.setEnabled(bool(link))
            self.draw_code()

    def draw_code(self):
        if self.phone and self.visible_code:
            self.code.setStyleSheet("background:white;border-radius:8px")
            self.code.setPixmap(qr_pixmap(self.phone))
        else:
            self.code.setStyleSheet("background:#0b1017;border:1px dashed #445064;border-radius:10px;color:#adb8ca")
            self.code.setText("QR hidden" if not self.visible_code else "Waiting for a phone link…")
        self.toggle_btn.setText("Hide QR" if self.visible_code else "Show QR")

    def toggle(self):
        self.visible_code = not self.visible_code
        self.draw_code()

    def open_local(self):
        if self.local:
            try:
                os.startfile(self.local)
            except OSError:
                self.waitress[1].setText("Unable to open your default browser. Check Windows settings.")

    def copy(self):
        if self.phone:
            QApplication.clipboard().setText(self.phone)
            self.copy_btn.setText("Copied")
            QTimer.singleShot(1800, self.reset_copy)

    def reset_copy(self):
        self.copy_btn.setText("Copy phone link")

    def closeEvent(self, event):
        if self.ended:
            event.accept()
            return
        event.ignore()
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self.local = self.phone = ""
        for btn in (self.switch_btn, self.open_btn, self.toggle_btn, self.copy_btn):
            btn.setEnabled(False)
        set_status(self.waitress, "Stopping", GOLD, "Closing the local website.")
        set_status(self.cloudflare, "Stopping", GOLD, "Closing phone access.")
        self.hint.setText("Phone link disabled.")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("Stopping…")
        self.footer.setText("Stopping Waitress and the phone tunnel…")
        self.draw_code()
        self.code.setText("Stopping…")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI"))
    dialog = ModeDialog()
    if not dialog.exec():
        sys.exit(0)
    os.environ["PARKING_QUICK_DEMO"] = "1" if dialog.quick.isChecked() else "0"
    window = Panel(hardware=dialog.selection())
    window.show()
    sys.exit(app.exec())
