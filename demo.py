"""A simulated car, so the page can be used and checked without the ElmScan attached.

The fault set is a familiar one: a catalyst code, a lean code, a pending misfire
on cylinder 1, and a permanent catalyst code that survives an erase. Clearing
behaves the way a real car does. Mode 04 drops stored and pending codes, the
freeze frame, and monitor completion. It does not drop the permanent code, and
it turns the lamp off until the fault is seen again.
"""

from __future__ import annotations

import math
import time

from elm import (
    DtcRead,
    format_pct,
    format_rpm,
    format_speed,
    format_temp,
    format_trim,
    trim_hint,
)
from report import build_report, voltage_note

_VIN = "DEM0ELMSCAN5TEST1"


def _ecu(code: str, header: str = "7E8", label: str = "Engine (7E8)") -> dict:
    return {"code": code, "ecu": header, "ecu_label": label}


def _monitors(complete: bool) -> list[dict]:
    rows = (
        ("Misfire", True),
        ("Fuel system", True),
        ("Components", True),
        ("Catalyst", True),
        ("Heated catalyst", False),
        ("Evaporative system", True),
        ("Secondary air", False),
        ("A/C refrigerant", False),
        ("Oxygen sensor", True),
        ("Oxygen sensor heater", True),
        ("EGR and/or VVT", True),
    )
    return [
        {"name": name, "supported": supported, "complete": bool(complete and supported)}
        for name, supported in rows
    ]


def _reading(pid: str, label: str, value: float, text: str, hint: str | None = None) -> dict:
    return {"pid": pid, "label": label, "value": value, "text": text, "hint": hint}


class DemoCar:
    def __init__(self):
        self.cleared = False
        self.port = "demo"
        self.trace: list[dict] = []
        voltage = 14.2
        self.info = {
            "version": "ELM327 v1.4b (simulated)",
            "voltage": voltage,
            "voltage_note": voltage_note(voltage),
            "port": "demo",
            "baud": None,
            "vehicle": True,
            "protocol_name": "ISO 15765-4 (CAN 11/500)",
            "protocol_id": "A6",
            "vehicle_error": None,
            "name": "Simulated car",
        }

    def close(self) -> None:
        return None

    def command(self, cmd: str, timeout: float = 2) -> str:
        cmd = cmd.strip().upper()
        if cmd in {"ATI", "ATZ"}:
            response = "ELM327 v1.4b"
        elif cmd == "ATRV":
            response = "14.2V"
        elif cmd == "ATDP":
            response = "ISO 15765-4 (CAN 11/500)"
        elif cmd == "010C":
            response = "41 0C 0B E0"
        else:
            response = "OK"
        self.trace.append({"cmd": cmd, "response": response})
        return response + "\r>"

    def clear(self) -> dict:
        self.cleared = True
        return {
            "ok": True,
            "message": (
                "The simulated car confirmed the erase. Stored and pending codes, the freeze frame, "
                "and the readiness monitors were reset. The permanent P0420 is still there, which is "
                "what a real car does."
            ),
        }

    def live(self) -> dict:
        return {"sensors": self._live_sensors(), "distances": self._distances(), "standard": "OBD-II (CARB)"}

    def diagnose(self, progress=None) -> dict:
        say = progress or (lambda _message: None)
        for message in (
            "Checking that the car is answering",
            "Reading which sensors this car supports",
            "Reading the check-engine lamp and the readiness monitors",
            "Reading stored codes",
            "Reading pending codes",
            "Reading permanent codes",
            "Reading the freeze frame",
            "Reading the VIN",
            "Reading a snapshot of the engine",
        ):
            say(message)
            time.sleep(0.04)
        if self.cleared:
            stored = DtcRead("ok", "", [])
            pending = DtcRead("ok", "", [])
            mil = {"on": False, "dtc_count": 0}
            monitors_done = False
            freeze = {
                "status": "none",
                "message": "No freeze frame is stored. Erasing removed it.",
                "dtc": None,
                "title": None,
                "sensors": [],
            }
        else:
            stored = DtcRead("ok", "", [_ecu("P0420"), _ecu("P0171")])
            pending = DtcRead("ok", "", [_ecu("P0301")])
            mil = {"on": True, "dtc_count": 2}
            monitors_done = True
            freeze = {
                "status": "ok",
                "message": "",
                "dtc": "P0420",
                "title": None,
                "sensors": self._freeze_sensors(),
            }
        permanent = DtcRead("ok", "", [_ecu("P0420")])
        # A catalyst that has not completed its monitor is the interesting row
        # on the uncleared car. Completion of the other monitors is what a
        # car looks like after a normal drive with one failed test.
        readiness = {"ignition": "spark", "monitors": _monitors(True)}
        if monitors_done:
            for monitor in readiness["monitors"]:
                if monitor["name"] in {"Catalyst", "Evaporative system"}:
                    monitor["complete"] = False
        else:
            readiness["monitors"] = _monitors(False)
        report = build_report(
            demo=True,
            adapter=self.info,
            mil=mil,
            readiness=readiness,
            stored=stored,
            pending=pending,
            permanent=permanent,
            freeze=freeze,
            vin=_VIN,
            sensors=self._live_sensors(),
            distances=self._distances(),
            standard="OBD-II (CARB)",
            errors=[],
            trace=list(self.trace[-20:]),
        )
        return report

    def _distances(self) -> dict:
        if self.cleared:
            return {"since_clear_text": "0 mi (0 km)"}
        return {"mil_text": "128 mi (206 km)", "since_clear_text": "840 mi (1,352 km)"}

    def _freeze_sensors(self) -> list[dict]:
        return [
            _reading("0C", "Engine speed", 1800, format_rpm(1800)),
            _reading("0D", "Vehicle speed", 72, format_speed(72)),
            _reading("05", "Coolant", 90, format_temp(90)),
            _reading("04", "Engine load", 35, format_pct(35)),
            _reading("06", "Short-term fuel trim, bank 1", 12.0, format_trim(12)),
            _reading("07", "Long-term fuel trim, bank 1", 22.0, format_trim(22), trim_hint(22)),
        ]

    def _live_sensors(self) -> list[dict]:
        now = time.time()
        rpm = 760 + 35 * math.sin(now * 2.1)
        load = 18 + 3 * math.sin(now * 0.7)
        return [
            _reading("0C", "Engine speed", rpm, format_rpm(rpm)),
            _reading("0D", "Vehicle speed", 0, format_speed(0)),
            _reading("05", "Coolant", 91, format_temp(91)),
            _reading("04", "Engine load", load, format_pct(load)),
            _reading("11", "Throttle", 2.4, format_pct(2.4)),
            _reading("06", "Short-term fuel trim, bank 1", 6.5, format_trim(6.5)),
            _reading("07", "Long-term fuel trim, bank 1", 22.0, format_trim(22), trim_hint(22)),
            _reading("0B", "Manifold pressure", 32, "32 kPa"),
            _reading("42", "Module voltage", 14.18, "14.18 V"),
        ]
