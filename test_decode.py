"""Parser and page tests. No adapter and no radio required."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from app import SESSION, Handler
from demo import DemoCar
from dtcs import decode_bytes, lookup
from elm import (
    Elm327,
    extract_vin,
    frames_for,
    parse_dtcs,
    parse_pid01,
    pids_from_bitmap,
    saw_service,
)
from http.server import ThreadingHTTPServer
from link import parse_devices
from report import voltage_note


def can(header: str, payload: bytes) -> str:
    return header + payload.hex().upper() + "\r>"


def colon_vin(vin: str) -> str:
    payload = bytes([0x49, 0x02, 0x01]) + vin.encode("ascii")
    parts = [payload[0:6], payload[6:13], payload[13:20]]
    lines = [f"{len(payload):03X}"]
    for index, part in enumerate(parts):
        lines.append(f"{index}:{part.hex().upper()}")
    return "\r".join(lines) + "\r>"


class FakePort:
    def __init__(self, replies: dict):
        self.replies = {key.upper(): value for key, value in replies.items()}
        self.buffer = b""
        self.timeout = 0.01

    def reset_input_buffer(self):
        self.buffer = b""

    def write(self, data: bytes):
        cmd = data.decode("ascii").strip().upper()
        self.buffer += self.replies.get(cmd, "NO DATA\r>").encode("latin1")
        return len(data)

    def flush(self):
        return None

    def read(self, n=1):
        if not self.buffer:
            return b""
        chunk = self.buffer[:n]
        self.buffer = self.buffer[n:]
        return chunk

    @property
    def in_waiting(self):
        return len(self.buffer)

    def close(self):
        return None


class DecodeTests(unittest.TestCase):
    def test_second_digit_is_only_two_bits(self):
        for high in range(256):
            for low in range(256):
                code = decode_bytes(high, low)
                if high == 0 and low == 0:
                    self.assertIsNone(code)
                else:
                    self.assertRegex(code, r"^[PCBU][0-3][0-9A-F]{3}$")

    def test_known_bytes(self):
        self.assertEqual(decode_bytes(0x04, 0x20), "P0420")
        self.assertEqual(decode_bytes(0x01, 0x71), "P0171")
        self.assertEqual(decode_bytes(0x03, 0x01), "P0301")
        self.assertEqual(decode_bytes(0x40, 0x35), "C0035")
        self.assertEqual(decode_bytes(0xC1, 0x00), "U0100")
        self.assertEqual(decode_bytes(0x0A, 0x80), "P0A80")

    def test_lookup_generic_and_manufacturer(self):
        catalyst = lookup("P0420")
        self.assertIn("Catalyst", catalyst["title"])
        self.assertEqual(catalyst["scope"], "Generic")
        self.assertTrue(catalyst["note"])
        made = lookup("P1300")
        self.assertEqual(made["scope"], "Manufacturer-specific")
        self.assertIn("different makes", made["note"].lower())
        self.assertIn("cylinder 1", lookup("P0351")["title"].lower())
        self.assertIn("Cylinder 4", lookup("P0304")["title"])

    def test_spaced_and_header_dtcs(self):
        result = parse_dtcs("SEARCHING...\r7E8 43 01 71 04 20\r>", 0x43, "03")
        self.assertEqual(result.status, "ok")
        self.assertEqual([item["code"] for item in result.codes], ["P0171", "P0420"])
        self.assertEqual(result.codes[0]["ecu"], "7E8")

    def test_two_modules(self):
        result = parse_dtcs("7E84301710174\r7E9430700\r>", 0x43, "03")
        self.assertEqual(
            [(item["ecu"], item["code"]) for item in result.codes],
            [("7E8", "P0171"), ("7E8", "P0174"), ("7E9", "P0700")],
        )
        self.assertIn("Transmission", result.codes[2]["ecu_label"])

    def test_iso9141_checksum_and_frame_echo(self):
        stored = parse_dtcs("486B0043030100000000FA\r>", 0x43, "03")
        self.assertEqual([item["code"] for item in stored.codes], ["P0301"])
        pending = parse_dtcs("486B0047030100000000FE\r>", 0x47, "07")
        self.assertEqual([item["code"] for item in pending.codes], ["P0301"])
        frames = frames_for("486B004202000301FB\r>", 0x42, 0x02, "020200")
        self.assertEqual(frames[0][0], "486B00")
        self.assertEqual(frames[0][1][:2], bytes.fromhex("0301"))

    def test_pci_and_legacy_headers(self):
        pci = parse_dtcs(can("7E8", bytes([0x06, 0x43, 0x01, 0x33, 0x00, 0x00, 0x00])), 0x43, "03")
        self.assertEqual([item["code"] for item in pci.codes], ["P0133"])
        legacy = parse_dtcs("486B104301330420\r>", 0x43, "03")
        self.assertEqual([item["code"] for item in legacy.codes], ["P0133", "P0420"])
        self.assertEqual(legacy.codes[0]["ecu"], "486B10")

    def test_empty_and_no_data(self):
        empty = parse_dtcs("43 00 00 00 00 00 00\r>", 0x43, "03")
        self.assertEqual(empty.status, "ok")
        self.assertEqual(empty.codes, [])
        quiet = parse_dtcs("NO DATA\r>", 0x43, "03")
        self.assertEqual(quiet.status, "no_data")
        down = parse_dtcs("UNABLE TO CONNECT\r>", 0x43, "03")
        self.assertEqual(down.status, "error")
        self.assertIn("ignition", down.message.lower())

    def test_pid01_and_support_bitmap(self):
        parsed = parse_pid01(bytes.fromhex("8207E501"))
        self.assertTrue(parsed["on"])
        self.assertEqual(parsed["dtc_count"], 2)
        self.assertEqual(parsed["ignition"], "spark")
        by_name = {item["name"]: item for item in parsed["monitors"]}
        self.assertTrue(by_name["Misfire"]["complete"])
        self.assertTrue(by_name["Catalyst"]["supported"])
        self.assertFalse(by_name["Catalyst"]["complete"])
        self.assertFalse(by_name["Heated catalyst"]["supported"])
        support = pids_from_bitmap(bytes.fromhex("BE3FA813"), 0x00)
        self.assertIn(0x0C, support)
        self.assertIn(0x20, support)
        self.assertNotIn(0x02, support)
        nxt = pids_from_bitmap(bytes.fromhex("80028000"), 0x20)
        self.assertIn(0x21, nxt)
        self.assertIn(0x2F, nxt)
        self.assertIn(0x31, nxt)
        self.assertNotIn(0x40, nxt)

    def test_vin_colon_and_iso(self):
        vin = "DEM0ELMSCAN5TEST1"
        self.assertEqual(extract_vin(colon_vin(vin)), vin)
        iso = "\r".join([
            "49020100000044",
            "490202454D3045",
            "4902034C4D5343",
            "490204414E3554",
            "49020545535431",
        ])
        self.assertEqual(extract_vin(iso + "\r>"), vin)
        framed = frames_for(can("7E8", bytes.fromhex("41018207E501")), 0x41, 0x01, "0101")
        self.assertEqual(framed[0][0], "7E8")
        self.assertEqual(framed[0][1].hex(), "8207e501")

    def test_clear_response_and_voltage_note(self):
        self.assertTrue(saw_service("7E844\r>", 0x44, "04"))
        self.assertFalse(saw_service("NO DATA\r>", 0x44, "04"))
        self.assertIn("Battery", voltage_note(12.6))
        self.assertIn("Charging", voltage_note(14.2))
        self.assertIn("ignition", voltage_note(0.2).lower())

    def test_scripted_elm_read(self):
        vin = "DEM0ELMSCAN5TEST1"
        replies = {
            "0100": "SEARCHING...\r" + can("7E8", bytes([0x41, 0x00, 0xBE, 0x3F, 0xA8, 0x13])),
            "ATDP": "ISO 15765-4 (CAN 11/500)\r>",
            "ATDPN": "A6\r>",
            "0120": can("7E8", bytes([0x41, 0x20, 0x80, 0x02, 0x80, 0x00])),
            "0101": can("7E8", bytes([0x41, 0x01, 0x82, 0x07, 0xE5, 0x01])),
            "03": "7E8 43 01 71 04 20\r>",
            "07": can("7E8", bytes([0x47, 0x03, 0x01])),
            "0A": can("7E8", bytes([0x4A, 0x04, 0x20])),
            "0202": can("7E8", bytes([0x42, 0x02, 0x04, 0x20])),
            "0200": can("7E8", bytes([0x42, 0x00, 0x58, 0x18, 0x00, 0x00])),
            "0205": can("7E8", bytes([0x42, 0x05, 0x82])),
            "020C": can("7E8", bytes([0x42, 0x0C, 0x1C, 0x20])),
            "0902": colon_vin(vin),
            "010C": can("7E8", bytes([0x41, 0x0C, 0x1C, 0x20])),
            "0105": can("7E8", bytes([0x41, 0x05, 0x82])),
            "ATRV": "12.6V\r>",
        }
        elm = Elm327("/dev/fake")
        elm.ser = FakePort(replies)
        report = elm.diagnose(progress=lambda _message: None)
        self.assertFalse(report["demo"])
        self.assertTrue(report["mil"]["on"])
        self.assertEqual(report["mil"]["dtc_count"], 2)
        self.assertEqual([item["code"] for item in report["stored"]["codes"]], ["P0171", "P0420"])
        self.assertEqual([item["code"] for item in report["pending"]["codes"]], ["P0301"])
        self.assertEqual([item["code"] for item in report["permanent"]["codes"]], ["P0420"])
        self.assertEqual(report["vin"], vin)
        self.assertEqual(report["adapter"]["voltage"], 12.6)
        self.assertIn("CAN 11/500", report["adapter"]["protocol_name"])
        self.assertEqual(report["freeze"]["dtc"], "P0420")
        freeze = {item["label"]: item["text"] for item in report["freeze"]["sensors"]}
        self.assertEqual(freeze["Coolant"], "194°F (90°C)")
        self.assertEqual(freeze["Engine speed"], "1,800 rpm")
        self.assertIn("Catalyst", report["text"])
        self.assertTrue(any("misfire" in note.lower() for note in report["warnings"]))
        joined = " ".join(item["cmd"] for item in report["trace"])
        self.assertIn("03", joined)
        self.assertNotIn("0140", joined)

    def test_bluetooth_names(self):
        sample = "\n".join([
            "[NEW] Device 00:1D:A5:00:12:34 ScanTool.net-1A2B",
            "[CHG] Device 00:1D:A5:00:12:34 RSSI: -62",
            "[NEW] Device AA:BB:CC:DD:EE:FF Headphones",
            "Device 11:22:33:44:55:66 OBDII",
        ])
        devices = parse_devices(sample)
        self.assertEqual(devices[0]["name"], "ScanTool.net-1A2B")
        self.assertTrue(devices[0]["likely"])
        self.assertEqual(devices[0]["rssi"], -62)
        self.assertEqual(devices[-1]["name"], "Headphones")
        self.assertFalse(devices[-1]["likely"])


class PageTests(unittest.TestCase):
    def setUp(self):
        if SESSION.reader is not None:
            SESSION.reader.close()
        SESSION.reader = None
        SESSION.demo = False
        SESSION.last = None
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.server_close)
        port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{port}"

    def _json(self, path, body=None, method=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def _report(self):
        request = urllib.request.Request(self.base + "/api/diagnose", data=b"{}", method="POST")
        with urllib.request.urlopen(request, timeout=10) as response:
            lines = [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
        reports = [line["report"] for line in lines if line.get("event") == "report"]
        self.assertTrue(reports, lines)
        return reports[-1]

    def test_page_and_refuses_to_read_when_disconnected(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as response:
            html = response.read().decode()
        self.assertIn("Check engine", html)
        self.assertIn("1234", html)
        code, body = self._json("/api/diagnose", {})
        self.assertEqual(code, 409)
        self.assertIn("Not connected", body["error"])

    def test_demo_round_trip(self):
        code, body = self._json("/api/demo", {})
        self.assertEqual(code, 200)
        self.assertTrue(body["demo"])
        report = self._report()
        self.assertTrue(report["mil"]["on"])
        self.assertEqual([item["code"] for item in report["stored"]["codes"]], ["P0420", "P0171"])
        self.assertEqual([item["code"] for item in report["pending"]["codes"]], ["P0301"])
        self.assertEqual([item["code"] for item in report["permanent"]["codes"]], ["P0420"])
        self.assertEqual(report["vin"], "DEM0ELMSCAN5TEST1")
        self.assertIn("194°F", report["text"])
        self.assertTrue(report["saved"].startswith("reports/demo-"))
        code, cleared = self._json("/api/clear", {})
        self.assertEqual(code, 200)
        self.assertTrue(cleared["ok"])
        report = self._report()
        self.assertFalse(report["mil"]["on"])
        self.assertEqual(report["stored"]["codes"], [])
        self.assertEqual(report["pending"]["codes"], [])
        self.assertEqual([item["code"] for item in report["permanent"]["codes"]], ["P0420"])
        self.assertIsNone(report["freeze"]["dtc"])
        # The same object the page would see on a refresh.
        code, session = self._json("/api/session")
        self.assertEqual(code, 200)
        self.assertTrue(session["connected"])
        self.assertFalse(session["report"]["mil"]["on"])


class DemoDirectTests(unittest.TestCase):
    def test_clear_keeps_permanent(self):
        car = DemoCar()
        first = car.diagnose()
        self.assertTrue(first["mil"]["on"])
        self.assertTrue(car.clear()["ok"])
        second = car.diagnose()
        self.assertFalse(second["mil"]["on"])
        self.assertEqual([item["code"] for item in second["permanent"]["codes"]], ["P0420"])
        self.assertIsInstance(first["stored"], dict)


if __name__ == "__main__":
    unittest.main()
