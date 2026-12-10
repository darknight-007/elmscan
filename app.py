#!/usr/bin/env python3
"""Local check-engine reader for an ElmScan 5 Bluetooth adapter.

Serves a page on 127.0.0.1 only. The browser talks to this process, and this
process talks to the adapter over a serial port (Bluetooth rfcomm, or the
serial cable). Nothing is sent off the machine.

    python3 app.py
    # http://127.0.0.1:8765/
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import traceback
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import serial

from demo import DemoCar
from elm import Elm327, ElmError
from link import list_ports, prepare, scan

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
REPORTS = ROOT / "reports"

_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


class Busy(Exception):
    pass


class NotConnected(Exception):
    pass


class ClientGone(Exception):
    pass


class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.reader = None
        self.demo = False
        self.last = None


SESSION = Session()


@contextmanager
def locked(required: bool = True):
    if not SESSION.lock.acquire(timeout=30):
        raise Busy("The adapter is busy with another request.")
    try:
        if required and SESSION.reader is None:
            raise NotConnected("Not connected. Pair the ElmScan, or open the simulated car.")
        yield SESSION.reader
    finally:
        SESSION.lock.release()


def save_report(report: dict) -> str:
    REPORTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    prefix = "demo-" if report.get("demo") else ""
    path = REPORTS / f"{prefix}{stamp}.json"
    n = 1
    while path.exists():
        path = REPORTS / f"{prefix}{stamp}-{n}.json"
        n += 1
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return str(path.relative_to(ROOT))


def session_payload() -> dict:
    reader = SESSION.reader
    return {
        "connected": reader is not None,
        "demo": SESSION.demo,
        "info": dict(reader.info) if reader is not None else None,
        "report": SESSION.last,
    }


def static_file(url_path: str) -> Path | None:
    rel = "index.html" if url_path == "/" else unquote(url_path.lstrip("/"))
    if not rel or ".." in rel.split("/"):
        return None
    target = (STATIC / rel).resolve()
    root = STATIC.resolve()
    if target != root and root not in target.parents:
        return None
    if target.is_file():
        return target
    return None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/session":
            self._json(200, session_payload())
            return
        if path == "/api/ports":
            self._json(200, {"ports": list_ports()})
            return
        target = static_file(path)
        if target is None:
            self._json(404, {"error": "Not found."})
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _TYPES.get(target.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.started = False
        try:
            self._post()
        except ClientGone:
            return
        except Busy as exc:
            self._fail(409, str(exc))
        except NotConnected as exc:
            self._fail(409, str(exc))
        except (ElmError, ValueError, RuntimeError, serial.SerialException, OSError) as exc:
            self._fail(400, str(exc))
        except Exception as exc:
            traceback.print_exc()
            self._fail(500, f"The reader hit an unexpected error: {exc}")

    def _post(self):
        path = urlparse(self.path).path
        body = self._read_json()
        if path == "/api/bluetooth/scan":
            self._json(200, scan(int(body.get("seconds") or 8)))
            return
        if path == "/api/bluetooth/prepare":
            result = prepare(body.get("mac") or "", str(body.get("pin") or "1234"), int(body.get("channel") or 1))
            if not result.get("ok"):
                self._json(400, {"error": result.get("message"), "transcript": result.get("transcript")})
                return
            self._json(200, result)
            return
        if path == "/api/connect":
            self._connect(body)
            return
        if path == "/api/demo":
            self._demo()
            return
        if path == "/api/disconnect":
            self._disconnect()
            return
        if path == "/api/diagnose":
            self._diagnose()
            return
        if path == "/api/live":
            self._live()
            return
        if path == "/api/clear":
            self._clear()
            return
        if path == "/api/command":
            self._command(body)
            return
        self._json(404, {"error": "Not found."})

    def _connect(self, body: dict):
        port = str(body.get("port") or "")
        if not re.fullmatch(r"/dev/[A-Za-z0-9_./-]{1,200}|bt://[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}/[0-9]{1,2}", port):
            raise ValueError("Choose a serial port such as /dev/ttyUSB0, or pair the ElmScan.")
        baud = int(body.get("baud") or 38400)
        if baud not in {9600, 38400, 57600, 115200, 230400}:
            raise ValueError("Baud rate is not one this adapter uses.")
        protocol = str(body.get("protocol") or "0").upper()
        with locked(required=False):
            if SESSION.reader is not None:
                SESSION.reader.close()
                SESSION.reader = None
            elm = Elm327(port, baud=baud, protocol=protocol)
            info = elm.open()
            SESSION.reader = elm
            SESSION.demo = False
        self._json(200, {"ok": True, "info": info})

    def _demo(self):
        with locked(required=False):
            if SESSION.reader is not None:
                SESSION.reader.close()
            SESSION.reader = DemoCar()
            SESSION.demo = True
            info = dict(SESSION.reader.info)
        self._json(200, {"ok": True, "info": info, "demo": True})

    def _disconnect(self):
        with locked(required=False):
            if SESSION.reader is not None:
                SESSION.reader.close()
            SESSION.reader = None
            SESSION.demo = False
        self._json(200, {"ok": True})

    def _diagnose(self):
        with locked() as reader:
            self._start_stream()

            def progress(message: str):
                self._event({"event": "status", "message": message})

            report = reader.diagnose(progress)
            try:
                report["saved"] = save_report(report)
                report["text"] += f"\nSaved on this computer: {report['saved']}\n"
            except OSError as exc:
                report.setdefault("errors", []).append(f"Could not save the report: {exc}")
            SESSION.last = report
            self._event({"event": "report", "report": report})

    def _live(self):
        with locked() as reader:
            self._json(200, reader.live())

    def _clear(self):
        with locked() as reader:
            self._json(200, reader.clear())

    def _command(self, body: dict):
        cmd = str(body.get("cmd") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9 ]{1,20}", cmd):
            raise ValueError("Send a short adapter command, such as ATI, ATRV, or 010C.")
        with locked() as reader:
            raw = reader.command(cmd, timeout=8)
        self._json(200, {"cmd": cmd.upper(), "response": raw.replace("\r", "\n").strip()})

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or "0")
        if length > 65536:
            raise ValueError("That request is too large.")
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("The request was not valid JSON.") from exc

    def _json(self, code: int, obj: dict):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _fail(self, code: int, message: str):
        if self.started:
            try:
                self._event({"event": "error", "message": message})
            except ClientGone:
                return
            return
        self._json(code, {"error": message})

    def _start_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.started = True

    def _event(self, obj: dict):
        try:
            self.wfile.write((json.dumps(obj) + "\n").encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ClientGone() from exc

    def log_message(self, fmt: str, *args):
        print("%s %s" % (self.log_date_time_string(), fmt % args), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Local ElmScan check-engine reader")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        print("Warning: this page can erase codes, and it is not bound to localhost.", flush=True)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"ElmScan reader at http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        if SESSION.reader is not None:
            SESSION.reader.close()
        server.server_close()


if __name__ == "__main__":
    main()
