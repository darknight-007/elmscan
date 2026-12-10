"""ELM327 session for an ElmScan 5, over a serial port or Bluetooth rfcomm.

The ElmScan 5 speaks the ELM327 command set at 38400 or 9600 baud. Bluetooth
presents that as a serial port once it is bound to /dev/rfcomm0. The check-engine
lamp, stored codes, pending codes, and permanent codes are OBD-II modes 01, 03,
07, and 0A.
"""

from __future__ import annotations

import re
import threading
import time

import serial

from dtcs import decode_bytes, lookup
from link import RfcommLink, parse_bt_port
from report import build_report, voltage_note

_HEX_LINE = re.compile(r"[0-9A-F:]+")
_CAN11 = {
    "7E8": "Engine",
    "7E9": "Transmission",
    "7EA": "ABS or chassis",
    "7EB": "Body or restraints",
}
_OBD_STANDARDS = {
    1: "OBD-II (CARB)",
    2: "OBD (EPA)",
    3: "OBD and OBD-II",
    6: "EOBD (Europe)",
    7: "EOBD and OBD-II",
    8: "EOBD and OBD",
    9: "EOBD, OBD, and OBD-II",
    10: "JOBD (Japan)",
    11: "JOBD and OBD-II",
    13: "EOBD, JOBD, and OBD-II",
}


class ElmError(Exception):
    pass


class DtcRead:
    def __init__(self, status: str, message: str, codes: list[dict]):
        self.status = status
        self.message = message
        self.codes = codes


def looks_like_adapter(raw: str) -> bool:
    upper = raw.upper()
    return "ELM" in upper or "STN" in upper or "OBDLINK" in upper


def parse_version(raw: str) -> str | None:
    match = re.search(r"(ELM327[^\r\n>]*|STN[0-9A-Z. ]*|OBDLINK[^\r\n>]*)", raw, re.I)
    if not match:
        return None
    return re.sub(r"\s+", " ", match.group(1)).strip()


def parse_voltage(raw: str) -> float | None:
    match = re.search(r"(\d{1,2}\.\d)\s*V", raw, re.I)
    if not match:
        return None
    return float(match.group(1))


def explain_response(raw: str) -> str | None:
    upper = raw.upper()
    if "UNABLE TO CONNECT" in upper or ("BUS INIT" in upper and "ERROR" in upper):
        return (
            "The adapter could not start a session with the car. Seat the plug fully, "
            "turn the ignition to ON (the engine can stay off), and try again. "
            "On a car older than about 2008, leave the protocol on Auto."
        )
    if "CAN ERROR" in upper:
        return "CAN communication failed. Check the plug and the ignition, then try Auto protocol."
    if "BUS BUSY" in upper:
        return "The vehicle bus was busy. Wait a moment and read again."
    if "STOPPED" in upper:
        return "The adapter stopped waiting for the car."
    if re.search(r"(?:^|[\r\n])\s*\?\s*(?:[\r\n>]|$)", raw):
        return "The adapter did not understand the command."
    if "NO DATA" in upper:
        return "The adapter is on the line, but the car did not answer this request."
    if "ERROR" in upper:
        return "The adapter returned an error."
    return None


def ecu_label(header: str) -> str:
    header = (header or "").upper()
    if not header:
        return "Vehicle"
    if header in _CAN11:
        return f"{_CAN11[header]} ({header})"
    if len(header) == 6:
        source = header[-2:]
        name = {"10": "Engine", "18": "Transmission"}.get(source)
        if name:
            return f"{name} ({header})"
    return f"Module {header}"


def hexish_lines(raw: str, command: str | None = None) -> list[str]:
    drop = re.sub(r"[^0-9A-F]", "", (command or "").upper())
    lines = []
    for line in re.split(r"[\r\n]+", raw):
        cleaned = re.sub(r"\s+", "", line.replace(">", " ")).upper()
        if not cleaned or not _HEX_LINE.fullmatch(cleaned):
            continue
        pure = re.sub(r"[^0-9A-F]", "", cleaned)
        if drop and pure == drop:
            continue
        lines.append(cleaned)
    return lines


def logical_messages(raw: str, command: str | None = None) -> list[str]:
    """Reassemble ELM327 lines into one hex string per ECU message.

    Handles the short form (`7E8430133`) and the long form the chip uses for
    VIN and long code lists (`014` / `0:` / `1:`), with or without a header.
    """
    lines = hexish_lines(raw, command)
    messages: list[str] = []
    header = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if re.fullmatch(r"[0-9A-F]{3}|[0-9A-F]{8}", line) and (
            re.fullmatch(r"[0-9A-F]{3}", nxt) or re.match(r"[0-9A-F]:", nxt)
        ):
            header = line
            i += 1
            continue
        if re.fullmatch(r"[0-9A-F]{3}", line) and re.match(r"[0-9A-F]:", nxt):
            i += 1
            continue
        if re.match(r"[0-9A-F]:", line):
            parts = []
            while i < len(lines) and re.match(r"[0-9A-F]:", lines[i]):
                parts.append(re.sub(r"[^0-9A-F]", "", lines[i].split(":", 1)[1]))
                i += 1
            messages.append(header + "".join(parts))
            header = ""
            continue
        pure = re.sub(r"[^0-9A-F]", "", line)
        if len(pure) >= 2:
            messages.append(header + pure)
            header = ""
        i += 1
    return messages


def peel(hexline: str, service: int) -> tuple[str, str] | None:
    """Split a message into (header, hex after the service byte).

    ELM327 with headers on prefixes an 11-bit CAN id (3 hex digits), a 29-bit
    id (8), or a 3-byte legacy header (6). With CAN formatting off, a PCI byte
    sits between the header and the service byte.
    """
    service_hex = f"{service:02X}"
    text = re.sub(r"[^0-9A-F]", "", hexline.upper())
    if not text:
        return None
    # ISO 9141 prints a trailing checksum when headers are on. It is the sum
    # of the preceding bytes, and it is not a data byte.
    if len(text) >= 8 and len(text) % 2 == 0:
        raw = bytes.fromhex(text)
        if raw[0] in (0x48, 0x68) and (sum(raw[:-1]) & 0xFF) == raw[-1]:
            text = text[:-2]

    def take(header_len: int, pci: bool) -> tuple[str, str] | None:
        if len(text) < header_len + 2:
            return None
        header = text[:header_len]
        rest = text[header_len:]
        if pci:
            if len(rest) < 4 or rest[0] != "0" or rest[2:4] != service_hex:
                return None
            data = rest[4:]
        else:
            if not rest.startswith(service_hex):
                return None
            data = rest[2:]
        if len(data) % 2:
            data = data[:-1]
        return header, data

    if text.startswith(service_hex):
        found = take(0, False)
        return found
    for header_len in (3, 6, 8):
        found = take(header_len, False)
        if found:
            return found
        if header_len in (3, 8):
            found = take(header_len, True)
            if found:
                return found
    return None


def hex_to_bytes(text: str) -> bytes:
    cleaned = re.sub(r"[^0-9A-F]", "", text.upper())
    if len(cleaned) % 2:
        cleaned = cleaned[:-1]
    return bytes.fromhex(cleaned) if cleaned else b""


def frames_for(raw: str, service: int, pid: int | None = None, command: str | None = None) -> list[tuple[str, bytes]]:
    found = []
    for message in logical_messages(raw, command):
        peeled = peel(message, service)
        if not peeled:
            continue
        header, data_hex = peeled
        data = hex_to_bytes(data_hex)
        if pid is not None:
            if not data or data[0] != pid:
                continue
            data = data[1:]
        # Mode 02 requests that include a frame number come back with that
        # frame number echoed ahead of the data. 020200 -> 42 02 00 <dtc>.
        cmd = re.sub(r"[^0-9A-F]", "", (command or "").upper())
        if len(cmd) >= 6 and data and data[0] == int(cmd[4:6], 16):
            data = data[1:]
        found.append((header.upper(), data))
    return found


def saw_service(raw: str, service: int, command: str | None = None) -> bool:
    for message in logical_messages(raw, command):
        if peel(message, service):
            return True
    return False


def dtcs_from_data(header: str, data_hex: str) -> list[dict]:
    raw = hex_to_bytes(data_hex)
    codes = []
    seen = set()
    for index in range(0, len(raw) - 1, 2):
        code = decode_bytes(raw[index], raw[index + 1])
        if not code or (header, code) in seen:
            continue
        seen.add((header, code))
        codes.append({
            "code": code,
            "ecu": header.upper(),
            "ecu_label": ecu_label(header),
        })
    return codes


def parse_dtcs(raw: str, service: int, command: str | None = None) -> DtcRead:
    codes: list[dict] = []
    saw = False
    seen = set()
    for message in logical_messages(raw, command):
        peeled = peel(message, service)
        if not peeled:
            continue
        saw = True
        for item in dtcs_from_data(*peeled):
            key = (item["ecu"], item["code"])
            if key in seen:
                continue
            seen.add(key)
            codes.append(item)
    if saw:
        return DtcRead("ok", "", codes)
    explained = explain_response(raw)
    if explained:
        status = "no_data" if "did not answer this request" in explained else "error"
        return DtcRead(status, explained, [])
    if raw.strip():
        return DtcRead("error", "The adapter answered, but not with trouble-code data.", [])
    return DtcRead("no_data", "No answer from the adapter.", [])


def pids_from_bitmap(data: bytes, base: int) -> set[int]:
    if len(data) < 4:
        return set()
    mask = int.from_bytes(data[:4], "big")
    return {base + 1 + i for i in range(32) if mask & (1 << (31 - i))}


def parse_pid01(data: bytes) -> dict | None:
    if len(data) < 4:
        return None
    a, b, c, d = data[:4]
    compression = bool(b & 0x08)
    if compression:
        noncontinuous = (
            ("NMHC catalyst", 0),
            ("NOx/SCR", 1),
            ("Boost pressure", 3),
            ("Exhaust gas sensor", 5),
            ("Particulate filter", 6),
            ("EGR and/or VVT", 7),
        )
        ignition = "compression"
    else:
        noncontinuous = (
            ("Catalyst", 0),
            ("Heated catalyst", 1),
            ("Evaporative system", 2),
            ("Secondary air", 3),
            ("A/C refrigerant", 4),
            ("Oxygen sensor", 5),
            ("Oxygen sensor heater", 6),
            ("EGR and/or VVT", 7),
        )
        ignition = "spark"
    monitors = []
    for name, bit in (("Misfire", 0), ("Fuel system", 1), ("Components", 2)):
        supported = bool(b & (1 << bit))
        monitors.append({
            "name": name,
            "supported": supported,
            "complete": supported and not bool(b & (1 << (bit + 4))),
        })
    for name, bit in noncontinuous:
        supported = bool(c & (1 << bit))
        monitors.append({
            "name": name,
            "supported": supported,
            "complete": supported and not bool(d & (1 << bit)),
        })
    return {
        "on": bool(a & 0x80),
        "dtc_count": a & 0x7F,
        "ignition": ignition,
        "monitors": monitors,
    }


def prefer_engine(frames: list[tuple[str, bytes]]) -> bytes | None:
    if not frames:
        return None
    for header, data in frames:
        if header in {"7E8", "7E0"} or (len(header) == 6 and header.endswith("10")):
            return data
    return frames[0][1]


def vin_from_bytes(data: bytes) -> str | None:
    candidates = [data]
    if data and data[0] <= 4:
        candidates.append(data[1:])
    for candidate in candidates:
        chars = []
        for byte in candidate:
            if byte == 0:
                continue
            if 48 <= byte <= 57 or 65 <= byte <= 90 or 97 <= byte <= 122:
                chars.append(chr(byte).upper())
        text = "".join(chars)
        if len(text) >= 17:
            return text[:17]
    return None


def extract_vin(raw: str) -> str | None:
    iso = []
    for line in hexish_lines(raw):
        pure = re.sub(r"[^0-9A-F]", "", line)
        if re.fullmatch(r"4902[0-9A-F]{2}[0-9A-F]{8}", pure):
            iso.append(pure)
    if len(iso) >= 3:
        ordered = sorted(iso, key=lambda item: int(item[4:6], 16))
        vin = vin_from_bytes(bytes.fromhex("".join(item[6:] for item in ordered)))
        if vin:
            return vin
    for _header, data in frames_for(raw, 0x49, 0x02, "0902"):
        vin = vin_from_bytes(data)
        if vin:
            return vin
    return None


def format_temp(celsius: float) -> str:
    return f"{celsius * 9 / 5 + 32:.0f}°F ({celsius:.0f}°C)"


def format_rpm(rpm: float) -> str:
    return f"{rpm:,.0f} rpm"


def format_speed(kmh: float) -> str:
    return f"{kmh * 0.621371:.0f} mph ({kmh:.0f} km/h)"


def format_trim(percent: float) -> str:
    return f"{percent:+.1f}%"


def format_pct(percent: float) -> str:
    return f"{percent:.0f}%"


def format_volt(volts: float) -> str:
    return f"{volts:.2f} V"


def trim_hint(percent: float) -> str:
    if percent >= 15:
        return "Adding a lot of fuel. The engine is reading lean."
    if percent >= 8:
        return "Adding fuel. A little lean."
    if percent <= -15:
        return "Pulling a lot of fuel. The engine is reading rich."
    if percent <= -8:
        return "Pulling fuel. A little rich."
    return "Within a normal range."


def _temp(data: bytes) -> float:
    return data[0] - 40


def _pct_a(data: bytes) -> float:
    return data[0] * 100 / 255


def _trim(data: bytes) -> float:
    return (data[0] - 128) * 100 / 128


def _word(data: bytes) -> int:
    return (data[0] << 8) | data[1]


class _Pid:
    def __init__(self, pid, label, size, convert, format, hint=None):
        self.pid = pid
        self.label = label
        self.size = size
        self.convert = convert
        self.format = format
        self.hint = hint


def _runtime(seconds: float) -> str:
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} sec"
    return f"{secs} sec"


def _distance(km: float) -> str:
    return f"{km * 0.621371:.0f} mi ({km:.0f} km)"


SENSOR_PIDS: tuple[_Pid, ...] = (
    _Pid(0x0C, "Engine speed", 2, lambda d: _word(d) / 4, format_rpm),
    _Pid(0x0D, "Vehicle speed", 1, lambda d: float(d[0]), format_speed),
    _Pid(0x05, "Coolant", 1, _temp, format_temp),
    _Pid(0x0F, "Intake air", 1, _temp, format_temp),
    _Pid(0x04, "Engine load", 1, _pct_a, format_pct),
    _Pid(0x11, "Throttle", 1, _pct_a, format_pct),
    _Pid(0x06, "Short-term fuel trim, bank 1", 1, _trim, format_trim),
    _Pid(0x07, "Long-term fuel trim, bank 1", 1, _trim, format_trim, trim_hint),
    _Pid(0x08, "Short-term fuel trim, bank 2", 1, _trim, format_trim),
    _Pid(0x09, "Long-term fuel trim, bank 2", 1, _trim, format_trim, trim_hint),
    _Pid(0x0B, "Manifold pressure", 1, lambda d: float(d[0]), lambda v: f"{v:.0f} kPa"),
    _Pid(0x10, "Mass air flow", 2, lambda d: _word(d) / 100, lambda v: f"{v:.2f} g/s"),
    _Pid(0x0E, "Ignition timing", 1, lambda d: d[0] / 2 - 64, lambda v: f"{v:.1f}°"),
    _Pid(0x42, "Module voltage", 2, lambda d: _word(d) / 1000, format_volt),
    _Pid(0x14, "Upstream oxygen sensor, bank 1", 1, lambda d: d[0] / 200, lambda v: f"{v:.2f} V"),
    _Pid(0x2F, "Fuel level", 1, _pct_a, format_pct),
    _Pid(0x1F, "Run time", 2, lambda d: float(_word(d)), _runtime),
)
SENSOR_BY_PID = {item.pid: item for item in SENSOR_PIDS}
DISTANCE_PIDS = {0x21: "mil_text", 0x31: "since_clear_text"}
SNAPSHOT_ORDER = (
    0x0C, 0x0D, 0x05, 0x04, 0x06, 0x07, 0x08, 0x09, 0x0B, 0x0F, 0x10, 0x11,
    0x0E, 0x42, 0x14, 0x2F, 0x1F, 0x1C, 0x21, 0x31,
)
FREEZE_PIDS = (0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x11)
LIVE_PIDS = (0x0C, 0x0D, 0x05, 0x04, 0x06, 0x07, 0x0B, 0x11, 0x10, 0x0F, 0x42, 0x14)


def reading_from_bytes(pid: int, data: bytes) -> dict | None:
    spec = SENSOR_BY_PID.get(pid)
    if spec is None or len(data) < spec.size:
        return None
    value = spec.convert(data)
    hint = spec.hint(value) if spec.hint else None
    return {
        "pid": f"{pid:02X}",
        "label": spec.label,
        "value": value,
        "text": spec.format(value),
        "hint": hint,
    }


def _empty_freeze(message: str, status: str = "none") -> dict:
    return {"status": status, "message": message, "dtc": None, "title": None, "sensors": []}


class Elm327:
    def __init__(self, port: str, baud: int = 38400, protocol: str = "0"):
        self.port = port
        self.baud = int(baud)
        protocol = str(protocol or "0").upper()
        self.protocol = protocol if protocol in "0123456789A" else "0"
        self.ser = None
        self.trace: list[dict] = []
        self.info: dict = {}
        self.supported: set[int] = set()
        self.dead = False

    def open(self) -> dict:
        bauds = []
        # Bluetooth RFCOMM has no host-side baud. The rate is inside the adapter.
        candidates = (self.baud,) if self.port.startswith("bt://") else (self.baud, 38400, 9600)
        for baud in candidates:
            if baud not in bauds:
                bauds.append(baud)
        errors = []
        for baud in bauds:
            try:
                self._open_port(baud)
            except Exception as exc:
                errors.append(f"{baud} baud: {exc}")
                self._close_quiet()
                continue
            try:
                banner = self.command("ATZ", timeout=4)
            except ElmError as exc:
                errors.append(f"{baud} baud: {exc}")
                self._close_quiet()
                continue
            if not looks_like_adapter(banner):
                errors.append(f"{baud} baud: the port opened, but nothing identified itself as an ELM327")
                self._close_quiet()
                continue
            time.sleep(0.15)
            self.baud = baud
            self._configure()
            self.info = self._identify(banner)
            self._probe()
            return self.info
        self._close_quiet()
        detail = " ".join(errors[-2:])
        raise ElmError(
            "The ElmScan did not answer. Check the serial port, turn the ignition ON, "
            "and confirm this computer is paired with the adapter. " + detail
        )

    def close(self) -> None:
        try:
            if self.ser is not None:
                self.ser.close()
        except Exception:
            pass
        self.ser = None

    def _close_quiet(self) -> None:
        self.close()

    def _open_port(self, baud: int) -> None:
        box: dict = {}

        def run() -> None:
            try:
                if self.port.startswith("bt://"):
                    mac, channel = parse_bt_port(self.port)
                    box["ser"] = RfcommLink(mac, channel, timeout=0.1)
                    return
                kwargs = dict(
                    port=self.port,
                    baudrate=baud,
                    timeout=0.1,
                    write_timeout=2,
                    rtscts=False,
                    dsrdtr=False,
                )
                try:
                    box["ser"] = serial.Serial(exclusive=True, **kwargs)
                except TypeError:
                    box["ser"] = serial.Serial(**kwargs)
            except Exception as exc:
                box["err"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(8)
        if thread.is_alive():
            raise ElmError(
                f"Opening {self.port} timed out. If this is Bluetooth, the link is down. "
                "Turn the ignition on so the ElmScan has power, then pair again."
            )
        if "err" in box:
            err = box["err"]
            text = str(err)
            if self.port.startswith("bt://"):
                raise ElmError(
                    "Could not open the Bluetooth serial channel. The ElmScan only answers while the car "
                    "is powering it, so the ignition has to be ON. " + text
                ) from err
            if "Permission" in text or "denied" in text.lower():
                raise ElmError(
                    f"Cannot open {self.port}. Permission was denied. "
                    f"If the port is /dev/rfcomm0, run: sudo chgrp dialout {self.port} && sudo chmod 660 {self.port}"
                ) from err
            raise ElmError(text) from err
        self.ser = box["ser"]
        self.dead = False

    def command(self, cmd: str, timeout: float = 2.0) -> str:
        if self.dead or self.ser is None:
            raise ElmError("The adapter connection is closed.")
        cmd = cmd.strip().upper()
        try:
            self.ser.reset_input_buffer()
            self.ser.write((cmd + "\r").encode("ascii"))
            self.ser.flush()
            raw = self._read_until_prompt(timeout).replace("\x00", "")
        except ElmError:
            raise
        except (serial.SerialException, OSError) as exc:
            self.dead = True
            raise ElmError("The connection to the adapter dropped.") from exc
        self.trace.append({"cmd": cmd, "response": raw.replace("\r", "\n").strip()[:2000]})
        if len(self.trace) > 200:
            self.trace = self.trace[-200:]
        return raw

    def _read_until_prompt(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            waiting = self.ser.in_waiting or 0
            chunk = self.ser.read(waiting or 1)
            if chunk:
                buf += chunk
                if b">" in buf:
                    break
            elif waiting == 0:
                # A real port already waited for `timeout`. A fake port may not.
                time.sleep(0.01)
        return buf.decode("latin1", errors="replace")

    def _configure(self) -> None:
        for cmd in ("ATE0", "ATL0", "ATS0", "ATH1", "ATCAF1", "ATAT1", f"ATSP{self.protocol}"):
            response = self.command(cmd, timeout=2)
            if cmd.startswith("ATSP") and "?" in response and "OK" not in response.upper():
                raise ElmError("The adapter rejected the protocol setting.")

    def _identify(self, banner: str) -> dict:
        version = parse_version(banner) or parse_version(self.command("ATI", timeout=2)) or "ELM327"
        voltage = parse_voltage(self.command("ATRV", timeout=2))
        return {
            "version": version,
            "voltage": voltage,
            "voltage_note": voltage_note(voltage),
            "port": self.port,
            "baud": self.baud,
            "vehicle": False,
            "protocol_name": None,
            "protocol_id": None,
            "vehicle_error": None,
            "name": "ElmScan",
        }

    def _probe(self) -> None:
        raw = self.command("0100", timeout=20)
        frames = frames_for(raw, 0x41, 0x00, "0100")
        data = prefer_engine(frames)
        if data:
            self.info["vehicle"] = True
            self.info["vehicle_error"] = None
            self.supported |= pids_from_bitmap(data, 0x00)
            self.info["protocol_name"] = _plain_first(self.command("ATDP", timeout=2))
            self.info["protocol_id"] = _plain_first(self.command("ATDPN", timeout=2))
            return
        self.info["vehicle"] = False
        self.info["vehicle_error"] = explain_response(raw) or (
            "The car did not answer. Turn the ignition to ON. The engine can stay off. "
            "The Power light on the ElmScan is powered by the car, and it alternates red and yellow when the adapter has power."
        )

    def diagnose(self, progress=None) -> dict:
        say = progress or (lambda _message: None)
        mark = len(self.trace)
        say("Checking that the car is answering")
        try:
            self._probe()
        except ElmError as exc:
            self.info["vehicle"] = False
            self.info["vehicle_error"] = str(exc)
        if not self.info.get("vehicle"):
            empty = DtcRead("no_data", "Not read.", [])
            report = build_report(
                demo=False,
                adapter=self.info,
                mil=None,
                readiness=None,
                stored=empty,
                pending=empty,
                permanent=empty,
                freeze=_empty_freeze("Not read."),
                vin=None,
                sensors=[],
                distances={},
                standard=None,
                errors=[],
                trace=self.trace[mark:],
            )
            return report
        say("Reading which sensors this car supports")
        self._extend_support()
        say("Reading the check-engine lamp and the readiness monitors")
        mil, readiness = self._read_status()
        say("Reading stored codes")
        stored = self._read_dtc_mode("03", 0x43)
        say("Reading pending codes")
        pending = self._read_dtc_mode("07", 0x47)
        say("Reading permanent codes")
        permanent = self._read_dtc_mode("0A", 0x4A)
        say("Reading the freeze frame")
        freeze = self._read_freeze()
        say("Reading the VIN")
        vin = None if self.dead else self._read_vin()
        say("Reading a snapshot of the engine")
        sensors, distances, standard = self._read_pids(SNAPSHOT_ORDER)
        # Refresh voltage at the end so the report matches the moment of the read.
        if not self.dead:
            voltage = parse_voltage(self.command("ATRV", timeout=2))
            if voltage is not None:
                self.info["voltage"] = voltage
                self.info["voltage_note"] = voltage_note(voltage)
        return build_report(
            demo=False,
            adapter=self.info,
            mil=mil,
            readiness=readiness,
            stored=stored,
            pending=pending,
            permanent=permanent,
            freeze=freeze,
            vin=vin,
            sensors=sensors,
            distances=distances,
            standard=standard,
            errors=[],
            trace=self.trace[mark:],
        )

    def live(self) -> dict:
        if self.dead:
            raise ElmError("The connection to the adapter dropped.")
        if not self.info.get("vehicle"):
            self._probe()
        if not self.info.get("vehicle"):
            raise ElmError(self.info.get("vehicle_error") or "The car is not answering.")
        if not self.supported:
            self._extend_support()
        sensors, distances, standard = self._read_pids(LIVE_PIDS)
        return {"sensors": sensors, "distances": distances, "standard": standard}

    def clear(self) -> dict:
        raw = self.command("04", timeout=8)
        if saw_service(raw, 0x44, "04"):
            return {
                "ok": True,
                "message": (
                    "The car confirmed the erase. Stored codes, pending codes, the freeze frame, "
                    "and the inspection monitors were reset. Permanent codes stay until the car "
                    "completes the test that failed and finds the fault gone. If the fault is still "
                    "there, the light comes back."
                ),
            }
        return {
            "ok": False,
            "message": explain_response(raw) or "The car did not confirm the erase. The codes were left as they were.",
        }

    def _extend_support(self) -> None:
        if self.dead:
            return
        if 0x20 in self.supported:
            self._merge_bitmap(0x20)
        if 0x40 in self.supported:
            self._merge_bitmap(0x40)

    def _merge_bitmap(self, pid: int) -> None:
        if self.dead:
            return
        try:
            raw = self.command(f"01{pid:02X}", timeout=3)
        except ElmError:
            return
        data = prefer_engine(frames_for(raw, 0x41, pid, f"01{pid:02X}"))
        if data:
            self.supported |= pids_from_bitmap(data, pid)

    def _read_status(self) -> tuple[dict | None, dict | None]:
        if self.dead:
            return None, None
        try:
            raw = self.command("0101", timeout=5)
        except ElmError:
            return None, None
        data = prefer_engine(frames_for(raw, 0x41, 0x01, "0101"))
        if not data:
            return None, None
        parsed = parse_pid01(data)
        if not parsed:
            return None, None
        mil = {"on": parsed["on"], "dtc_count": parsed["dtc_count"]}
        readiness = {"ignition": parsed["ignition"], "monitors": parsed["monitors"]}
        return mil, readiness

    def _read_dtc_mode(self, cmd: str, service: int) -> DtcRead:
        if self.dead:
            return DtcRead("error", "The connection dropped before this request.", [])
        try:
            raw = self.command(cmd, timeout=8)
        except ElmError as exc:
            return DtcRead("error", str(exc), [])
        return parse_dtcs(raw, service, cmd)

    def _read_vin(self) -> str | None:
        try:
            raw = self.command("0902", timeout=8)
        except ElmError:
            return None
        return extract_vin(raw)

    def _read_freeze(self) -> dict:
        if self.dead:
            return _empty_freeze("The connection dropped before the freeze frame was read.", "error")
        raw = self._mode02("0202")
        frames = frames_for(raw or "", 0x42, 0x02, "0202")
        data = prefer_engine(frames)
        if data is None or len(data) < 2 or decode_bytes(data[0], data[1]) is None:
            # Some ECUs want the frame number as a third byte.
            raw = self._mode02("020200")
            frames = frames_for(raw or "", 0x42, 0x02, "020200")
            data = prefer_engine(frames)
        if data is None or len(data) < 2:
            return _empty_freeze("No freeze frame is stored.")
        code = decode_bytes(data[0], data[1])
        if not code:
            return _empty_freeze("No freeze frame is stored.")
        supported = self._freeze_supported()
        sensors = []
        for pid in FREEZE_PIDS:
            if supported and pid not in supported:
                continue
            spec = SENSOR_BY_PID.get(pid)
            if spec is None or self.dead:
                continue
            blob = self._mode02_pid(pid)
            if blob is None:
                continue
            reading = reading_from_bytes(pid, blob)
            if reading:
                sensors.append(reading)
        return {"status": "ok", "message": "", "dtc": code, "title": lookup(code)["title"], "sensors": sensors}

    def _freeze_supported(self) -> set[int]:
        for cmd in ("0200", "020000"):
            raw = self._mode02(cmd)
            data = prefer_engine(frames_for(raw or "", 0x42, 0x00, cmd))
            if data:
                return pids_from_bitmap(data, 0x00)
        return set()

    def _mode02(self, cmd: str) -> str | None:
        if self.dead:
            return None
        try:
            return self.command(cmd, timeout=3)
        except ElmError:
            return None

    def _mode02_pid(self, pid: int) -> bytes | None:
        # This ISO 9141 ECU answers 0202 with NO DATA and 020200 with the frame
        # number echoed, so a bare request is retried with frame 0.
        for cmd in (f"02{pid:02X}", f"02{pid:02X}00"):
            raw = self._mode02(cmd)
            if raw is None:
                return None
            data = prefer_engine(frames_for(raw, 0x42, pid, cmd))
            if data:
                return data
        return None

    def _read_pids(self, order: tuple[int, ...]) -> tuple[list, dict, str | None]:
        sensors = []
        distances: dict = {}
        standard = None
        for pid in order:
            if self.dead:
                break
            if self.supported and pid not in self.supported:
                continue
            if pid == 0x1C:
                standard = self._read_standard()
                continue
            if pid in DISTANCE_PIDS:
                text = self._read_distance(pid)
                if text:
                    distances[DISTANCE_PIDS[pid]] = text
                continue
            if pid not in SENSOR_BY_PID:
                continue
            blob = self._mode01(pid)
            if blob is None:
                continue
            reading = reading_from_bytes(pid, blob)
            if reading:
                if pid == 0x14:
                    reading["hint"] = "One sample. A healthy upstream sensor switches between about 0.1 and 0.9 V, which a single reading cannot show."
                sensors.append(reading)
        return sensors, distances, standard

    def _mode01(self, pid: int) -> bytes | None:
        if self.dead:
            return None
        cmd = f"01{pid:02X}"
        try:
            raw = self.command(cmd, timeout=2.5)
        except ElmError:
            return None
        return prefer_engine(frames_for(raw, 0x41, pid, cmd))

    def _read_standard(self) -> str | None:
        data = self._mode01(0x1C)
        if not data:
            return None
        return _OBD_STANDARDS.get(data[0], f"OBD standard code {data[0]}")

    def _read_distance(self, pid: int) -> str | None:
        data = self._mode01(pid)
        if not data or len(data) < 2:
            return None
        return _distance(float(_word(data)))


def _plain_first(raw: str) -> str | None:
    for line in re.split(r"[\r\n]+", raw):
        text = line.replace(">", "").strip()
        if not text or text.upper() in {"OK", "SEARCHING...", "SEARCHING"}:
            continue
        return text
    return None
