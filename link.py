"""Bluetooth and serial-port discovery for an ElmScan 5.

The adapter is Bluetooth Classic (serial port profile), not BLE. It shows up
as a name like ScanTool.net-XXXX. The pairing PIN in the ScanTool quick start
is 1234, and the serial channel is 1. The session opens that channel with a
userspace RFCOMM socket. Binding /dev/rfcomm0 needs root, which this account
does not have without a password.
"""

from __future__ import annotations

import glob
import os
import pty
import re
import select
import socket
import subprocess
import time
from pathlib import Path

_MAC = re.compile(r"([0-9A-F]{2}(?::[0-9A-F]{2}){5})", re.I)
_LIKELY = re.compile(r"scantool|elmscan|elm327|\belm\b|obdii|obd-ii|\bobd\b|vgate|vlink|obdlink", re.I)


def parse_devices(text: str) -> list[dict]:
    devices: dict[str, dict] = {}
    for line in text.splitlines():
        match = _MAC.search(line)
        if not match:
            continue
        mac = match.group(1).upper()
        item = devices.setdefault(mac, {"mac": mac, "name": "", "rssi": None, "likely": False})
        rssi = re.search(r"RSSI:?\s*(-?\d+)", line, re.I)
        if rssi:
            item["rssi"] = int(rssi.group(1))
        if "Name:" in line:
            item["name"] = line.split("Name:", 1)[1].strip()
            continue
        if re.search(r"\bDevice\b", line, re.I):
            rest = line.split(mac, 1)[-1].strip()
            rest = re.sub(r"RSSI:.*$", "", rest, flags=re.I).strip()
            if rest and not rest.upper().startswith("RSSI"):
                item["name"] = rest
    for item in devices.values():
        item["likely"] = bool(_LIKELY.search(item["name"] or ""))
    return sorted(
        devices.values(),
        key=lambda item: (not item["likely"], -(item["rssi"] if item["rssi"] is not None else -999), item["name"]),
    )


def list_ports() -> list[dict]:
    ports = []
    seen = set()

    def add(path: str, label: str) -> None:
        if path in seen:
            return
        seen.add(path)
        ports.append({"path": path, "label": label})

    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            try:
                target = str(entry.resolve())
            except OSError:
                continue
            add(target, entry.name)
    for pattern, label in (
        ("/dev/rfcomm*", "Bluetooth serial"),
        ("/dev/ttyUSB*", "USB serial"),
        ("/dev/ttyACM*", "USB serial"),
    ):
        for path in sorted(glob.glob(pattern)):
            add(path, f"{label} ({os.path.basename(path)})")
    return ports


def scan(seconds: int = 8) -> dict:
    seconds = max(3, min(int(seconds), 20))
    try:
        subprocess.run(["bluetoothctl", "power", "on"], capture_output=True, text=True, timeout=8)
        scanned = subprocess.run(
            ["bluetoothctl", "--timeout", str(seconds), "scan", "on"],
            capture_output=True,
            text=True,
            timeout=seconds + 10,
        )
        known = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True, timeout=8)
    except FileNotFoundError:
        return {"ok": False, "error": "bluetoothctl is not installed (package bluez).", "devices": []}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Bluetooth scan timed out.", "devices": []}
    text = "\n".join([scanned.stdout or "", scanned.stderr or "", known.stdout or ""])
    return {"ok": True, "error": None, "devices": parse_devices(text)}


def _valid_mac(mac: str) -> str:
    mac = (mac or "").strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}", mac):
        raise ValueError("That Bluetooth address is not valid.")
    return mac


def pair_and_trust(mac: str, pin: str = "1234") -> str:
    """Pair using bluetoothctl. The ElmScan PIN is 1234 unless it was changed."""
    mac = _valid_mac(mac)
    if not re.fullmatch(r"[0-9]{4,8}", pin or ""):
        raise ValueError("The PIN should be 4 to 8 digits. The ElmScan default is 1234.")
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        ["bluetoothctl"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
    )
    os.close(slave)
    transcript = ""

    def send(line: str) -> None:
        try:
            os.write(master, (line + "\n").encode())
        except OSError:
            pass

    send("power on")
    send("agent KeyboardDisplay")
    send("default-agent")
    send(f"pair {mac}")
    deadline = time.monotonic() + 25
    sent_pin = False
    sent_yes = False
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.4)
        if master in ready:
            try:
                transcript += os.read(master, 4096).decode("utf-8", "replace")
            except OSError:
                break
        low = transcript.lower()
        if not sent_pin and any(phrase in low for phrase in ("enter pin", "request pin", "pin code", "enter passkey", "request passkey")):
            send(pin)
            sent_pin = True
        if not sent_yes and any(phrase in low for phrase in ("yes/no", "confirm passkey")):
            send("yes")
            sent_yes = True
        if any(phrase in low for phrase in ("pairing successful", "already exists", "already paired")):
            break
        if any(phrase in low for phrase in ("failed to pair", "authenticationfailed", "authentication failed")):
            break
    send(f"trust {mac}")
    time.sleep(0.3)
    send(f"connect {mac}")
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.3)
        if not ready:
            if "connection successful" in transcript.lower() or "already connected" in transcript.lower():
                break
            continue
        try:
            transcript += os.read(master, 4096).decode("utf-8", "replace")
        except OSError:
            break
    send("quit")
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
    try:
        os.close(master)
    except OSError:
        pass
    return transcript


def is_paired(mac: str) -> bool:
    try:
        info = subprocess.run(["bluetoothctl", "info", mac], capture_output=True, text=True, timeout=8)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return "Paired: yes" in (info.stdout or "")


def bt_port(mac: str, channel: int = 1) -> str:
    mac = _valid_mac(mac)
    channel = int(channel)
    if not 1 <= channel <= 30:
        raise ValueError("The RFCOMM channel should be between 1 and 30. The ElmScan uses 1.")
    return f"bt://{mac}/{channel}"


def parse_bt_port(port: str) -> tuple[str, int]:
    match = re.fullmatch(r"bt://([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})/(\d{1,2})", port.strip())
    if not match:
        raise ValueError("A Bluetooth port looks like bt://00:11:22:33:44:55/1.")
    channel = int(match.group(2))
    if not 1 <= channel <= 30:
        raise ValueError("The RFCOMM channel should be between 1 and 30. The ElmScan uses 1.")
    return match.group(1).upper(), channel


class RfcommLink:
    """Serial-shaped wrapper around a Bluetooth RFCOMM socket.

    The ElmScan accepts one command stream on channel 1. Baud rate is inside
    the adapter, between its Bluetooth module and the ELM chip, so this host
    does not set it.
    """

    def __init__(self, mac: str, channel: int, timeout: float = 0.1, write_timeout: float = 2):
        self.mac = mac
        self.channel = int(channel)
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.baudrate = 0
        self._buf = bytearray()
        self._sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        self._sock.settimeout(7)
        try:
            self._sock.connect((self.mac, self.channel))
        except OSError:
            self._sock.close()
            raise
        self._sock.settimeout(self.timeout)

    def _pull(self, wait: float) -> None:
        if wait <= 0:
            self._sock.setblocking(False)
        else:
            self._sock.settimeout(wait)
        try:
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    raise OSError("The Bluetooth link closed.")
                self._buf += chunk
                if wait > 0:
                    self._sock.setblocking(False)
                    wait = 0
        except (BlockingIOError, socket.timeout):
            return
        finally:
            try:
                self._sock.settimeout(self.timeout)
            except OSError:
                pass

    @property
    def in_waiting(self) -> int:
        self._pull(0)
        return len(self._buf)

    def read(self, size: int = 1) -> bytes:
        if size <= 0:
            return b""
        deadline = time.monotonic() + max(0.0, self.timeout or 0)
        while len(self._buf) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._pull(remaining)
        take = min(size, len(self._buf))
        out = bytes(self._buf[:take])
        del self._buf[:take]
        return out

    def write(self, data: bytes) -> int:
        self._sock.settimeout(self.write_timeout)
        self._sock.sendall(data)
        self._sock.settimeout(self.timeout)
        return len(data)

    def flush(self) -> None:
        return None

    def reset_input_buffer(self) -> None:
        self._pull(0)
        self._buf.clear()

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def bind_rfcomm(mac: str, channel: int = 1) -> str:
    mac = _valid_mac(mac)
    channel = int(channel)
    if not 1 <= channel <= 30:
        raise ValueError("The RFCOMM channel should be between 1 and 30. The ElmScan uses 1.")
    dev = "/dev/rfcomm0"
    subprocess.run(["rfcomm", "release", "0"], capture_output=True, text=True)
    command = ["rfcomm", "bind", "0", mac, str(channel)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        result = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True)
    if result.returncode != 0 or not os.path.exists(dev):
        detail = (result.stderr or result.stdout or "rfcomm bind failed").strip()
        raise RuntimeError(
            "Could not create /dev/rfcomm0 from here.\n"
            "Run these in a terminal, then press Connect on this page:\n"
            f"sudo rfcomm bind 0 {mac} {channel}\n"
            "sudo chgrp dialout /dev/rfcomm0 && sudo chmod 660 /dev/rfcomm0\n"
            f"({detail})"
        )
    if not os.access(dev, os.R_OK | os.W_OK):
        subprocess.run(["sudo", "-n", "chgrp", "dialout", dev], capture_output=True)
        subprocess.run(["sudo", "-n", "chmod", "660", dev], capture_output=True)
    if not os.access(dev, os.R_OK | os.W_OK):
        raise RuntimeError(
            f"{dev} exists, but this user cannot open it.\n"
            f"sudo chgrp dialout {dev} && sudo chmod 660 {dev}"
        )
    return dev


def prepare(mac: str, pin: str = "1234", channel: int = 1) -> dict:
    mac = _valid_mac(mac)
    transcript = pair_and_trust(mac, pin)
    paired = is_paired(mac)
    low = transcript.lower()
    if not paired and any(phrase in low for phrase in ("failed to pair", "authentication failed", "authenticationfailed")):
        return {
            "ok": False,
            "paired": False,
            "port": None,
            "message": (
                "Pairing failed. The ElmScan PIN is 1234. The adapter only advertises while the car is powering it, "
                "so the ignition has to be ON. Put the adapter in the diagnostic plug under the dash, driver's side, "
                "and scan again."
            ),
            "transcript": transcript[-1500:],
        }
    port = bt_port(mac, channel)
    return {
        "ok": True,
        "paired": paired or "pairing successful" in low,
        "port": port,
        "message": "Paired with the ElmScan. Next this page will open the Bluetooth serial channel.",
        "transcript": transcript[-1500:],
    }
