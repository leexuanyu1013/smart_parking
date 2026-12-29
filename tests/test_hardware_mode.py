import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import parking_system as p
import serve_waitress as w
import launch_parking as launcher


class HardwareTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(is_open=True)
        for ctx in (patch.object(p, "ser", self.device),
                    patch.dict(p.state, hw_synced=False, last_sensor_at=None,
                               pending_entry=None, exit_authorized=None, prev_ir1=None, prev_ir2=None),
                    patch.multiple(p, USE_SERIAL=True, IR_ACTIVE_LEVEL=1,
                                   SERIAL_PORT="COM4", BAUD_RATE=115200, DB_FILE="unused"),
                    patch.object(p, "refresh_ai_async")):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_legacy_button_cannot_confirm_payment(self):
        p.parse_serial_line("S:0,1,1,0,0,0")
        with patch.object(p, "complete_payment") as pay:
            p.parse_serial_line("PAY:BTN")
            pay.assert_not_called()

    def test_config(self):
        w.configure_device('["COM9",9600,0]')
        self.assertEqual((p.SERIAL_PORT, p.BAUD_RATE, p.IR_ACTIVE_LEVEL), ("COM9", 9600, 0))
        self.assertTrue(p.DB_FILE.endswith("parking_hardware.db"))
        p.parse_serial_line("S:0,1,0,1,0,1")
        self.assertEqual((p.state["ir1"], p.state["ir2"]), (1, 0))

    def test_invalid(self):
        for raw in ('["COM0",115200,1]', '["COM1",0,1]', '["COM1",9600,2]'):
            with self.assertRaises(ValueError):
                w.configure_device(raw)

    def test_freshness(self):
        self.assertEqual(p.serial_status(), "Waiting")
        p.send_to_esp32("PAY:OK")
        self.device.write.assert_not_called()
        p.parse_serial_line("P:0,0,0,1,0,0,3,0,0")
        self.assertEqual(p.state["bays"], [0, 1, 0, 0])
        self.assertEqual(p.serial_status(), "Synced")
        p.send_to_esp32("PAY:OK")
        self.device.write.assert_called_once_with(b"PAY:OK\n")
        p.state["last_sensor_at"] -= 6
        self.assertEqual(p.serial_status(), "Stale")
        p.send_to_esp32("C:OUT_OK,CAR001")
        self.assertEqual(self.device.write.call_count, 1)
        p.parse_serial_line("S:1,0,1,1,0,0")
        self.assertEqual(p.serial_status(), "Synced")

    def test_invalid_packets(self):
        for line in ("S:1", "S:1,2,0,0,0,0", "P:0,0,0,0,0,0,4,0,x", "S:0,0,0,0,0,0,5"):
            p.parse_serial_line(line)
        self.assertEqual(p.serial_status(), "Waiting")

    def test_unplug(self):
        self.device.readline.side_effect = [b"S:0,0,0,0,0,0\n", b"S:1,0,0,0,0,0\n", OSError()]
        self.device.close.side_effect = lambda: setattr(self.device, "is_open", False)
        with self.assertLogs(p.app.logger, level="ERROR"):
            p.serial_read_loop()
        self.assertFalse(p.state["entry_scan_requested"])
        self.assertEqual(p.serial_status(), "Disconnected")

    def test_hardware_access(self):
        client = p.app.test_client()
        p.state["entry_scan_requested"] = True
        for admin, code in [(False, 403), (True, 503)]:
            with client.session_transaction() as session:
                session.update(is_admin=admin, _csrf_token="abc")
            response = client.post("/scan/entry", data=dict(vehicle_id="CAR001", csrf_token="abc"))
            self.assertEqual(response.status_code, code)
        self.device.write.assert_not_called()

    def test_local_only(self):
        with patch.dict(os.environ, PARKING_DEVICE='["COM3",115200,1]', PARKING_LAUNCH_INVITE="a"*40,
                        PARKING_LAPTOP_KEY="b"*40, PARKING_LAPTOP_PORT="54321", HOST="127.0.0.1",
                        FLASK_SECRET_KEY="test"), patch.object(p, "USE_SERIAL", False), \
                patch.object(p, "ADMIN_PASSWORD", "test"), patch.dict(p.app.config, SESSION_COOKIE_SECURE=True), \
                patch.object(w, "configure_demo_access"), patch.object(p, "start_runtime"), patch.object(w, "serve") as serve:
            w.main()
            serve.assert_called_once_with(w.laptop_app, host="127.0.0.1", port=54321, threads=8)
            self.assertTrue(p.USE_SERIAL)

    def test_no_tunnel(self):
        with patch.object(launcher.subprocess, "Popen") as spawn, patch.object(launcher, "ready", return_value=True), \
                patch.object(launcher, "supervise_phone") as phone:
            launcher.run(Mock(), ["python"], ["cloudflared"], 5000, Mock(), Mock(side_effect=[False, True]),
                         Mock(), Mock(), ("COM3", 115200, 1))
            phone.assert_not_called()
            self.assertEqual(spawn.call_count, 1)
            self.assertIn("PARKING_DEVICE", spawn.call_args.kwargs["env"])


class SelectorTests(unittest.TestCase):
    def test_selection(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            import control_panel as ui
        except ImportError:
            self.skipTest("Requires panel dependencies")
        app = ui.QApplication.instance() or ui.QApplication([])
        dialog = ui.ModeDialog()
        self.assertIsNone(dialog.selection())
        with patch("serial.tools.list_ports.comports", return_value=[]) as ports:
            dialog.mode.setCurrentIndex(1)
            self.assertFalse(dialog.go.isEnabled())
            ports.return_value = [SimpleNamespace(device="COM9", description="USB")]
            dialog.refresh()
            self.assertTrue(dialog.go.isEnabled())
            self.assertEqual(dialog.selection(), ("COM9", 115200, 1))
            dialog.mode.setCurrentIndex(0)
            self.assertTrue(dialog.go.isEnabled())
            self.assertIsNone(dialog.selection())
        dialog.close()
