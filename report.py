"""Assemble a check-engine report the page and the saved file both use."""

from __future__ import annotations

from datetime import datetime

from dtcs import lookup


def voltage_note(volts: float | None) -> str:
    if volts is None:
        return "The adapter did not report a voltage."
    if volts < 6:
        return "Almost no voltage. The ElmScan is probably not seated, or the ignition is off. The adapter is powered by the car."
    if volts < 12.2:
        return "Low for a 12-volt system. The battery may be weak, or the ignition is off."
    if volts < 13.2:
        return "Battery voltage. Typical with the ignition on and the engine stopped."
    if volts <= 15.2:
        return "Charging voltage. The engine is likely running."
    return "High for a 12-volt system. The charging system may be overcharging."


def _enrich(item: dict) -> dict:
    meta = lookup(item.get("code") or "")
    merged = dict(item)
    merged.update(meta)
    return merged


def _section_message(status: str, codes: list, kind: str, fallback: str) -> str:
    if status == "ok" and not codes:
        return {
            "stored": "No stored codes. Nothing in this list is holding the light on.",
            "pending": "No pending codes. A pending code is a fault seen once, not yet confirmed.",
            "permanent": "No permanent codes.",
        }[kind]
    if status == "ok":
        return ""
    return fallback or "No answer."


def cross_warnings(stored: list[dict], pending: list[dict], voltage: float | None) -> list[str]:
    codes = {c["code"] for c in stored + pending}
    warns: list[str] = []
    misfire = {c for c in codes if re_misfire(c)}
    catalyst = codes & {"P0420", "P0430"}
    lean = codes & {"P0171", "P0174", "P2187"}
    if misfire and catalyst:
        warns.append(
            "A misfire code is present along with a catalyst code. Unburned fuel from the misfire "
            "can damage the converter, and it can make a healthy converter look failed. Find the misfire first."
        )
    if lean and catalyst:
        warns.append(
            "The engine is reporting lean and the catalyst looks inefficient. An exhaust leak or a lean "
            "mixture can set a catalyst code on a converter that is still fine. Sort the lean code first."
        )
    if voltage is not None and voltage < 12.2 and codes:
        warns.append(
            "System voltage is low. A weak battery sets odd sensor codes that disappear once the battery "
            "is charged. Check the battery and the charging voltage before chasing several unrelated codes."
        )
    if voltage is not None and voltage > 15.3:
        warns.append(
            "System voltage is high. An alternator that is overcharging can damage modules. "
            "Worth checking before a long drive."
        )
    return warns


def re_misfire(code: str) -> bool:
    return code.startswith("P030") or code.startswith("P031")


def build_report(
    *,
    demo: bool,
    adapter: dict,
    mil: dict | None,
    readiness: dict | None,
    stored,
    pending,
    permanent,
    freeze: dict,
    vin: str | None,
    sensors: list,
    distances: dict,
    standard: str | None,
    errors: list[str] | None = None,
    trace: list | None = None,
) -> dict:
    when = datetime.now().astimezone()
    stored_codes = [_enrich(c) for c in stored.codes]
    pending_codes = [_enrich(c) for c in pending.codes]
    permanent_codes = [_enrich(c) for c in permanent.codes]
    err = [e for e in (errors or []) if e]
    if not adapter.get("vehicle") and adapter.get("vehicle_error"):
        err.insert(0, adapter["vehicle_error"])
    warnings = []
    if demo:
        warnings.append(
            "This is a simulated car, so the page can be learned without the adapter. Nothing here is from a vehicle."
        )
    if adapter.get("vehicle"):
        warnings.extend(cross_warnings(stored_codes, pending_codes, adapter.get("voltage")))
    if mil and mil.get("on") and stored.status == "ok" and not stored_codes:
        if permanent_codes:
            warnings.append(
                "The lamp is on and the stored list is empty. The permanent codes below are still on record. "
                "Erasing does not remove a permanent code. It clears after the car completes the test that failed."
            )
        else:
            warnings.append(
                "The lamp is on, but the car returned no stored code. Leave the ignition on and read once more. "
                "If it stays empty, a module that did not answer may be commanding the lamp."
            )
    freeze = dict(freeze)
    if freeze.get("dtc"):
        freeze["title"] = lookup(freeze["dtc"])["title"]
        freeze["detail"] = lookup(freeze["dtc"])
    report = {
        "when": when.isoformat(timespec="seconds"),
        "when_text": when.strftime("%B %-d, %Y, %-I:%M %p"),
        "demo": demo,
        "adapter": {
            "version": adapter.get("version"),
            "voltage": adapter.get("voltage"),
            "voltage_note": adapter.get("voltage_note") or voltage_note(adapter.get("voltage")),
            "port": adapter.get("port"),
            "baud": adapter.get("baud"),
            "vehicle": bool(adapter.get("vehicle")),
            "protocol_name": adapter.get("protocol_name"),
            "protocol_id": adapter.get("protocol_id"),
            "name": adapter.get("name"),
        },
        "mil": mil,
        "readiness": readiness,
        "stored": {
            "status": stored.status,
            "message": _section_message(stored.status, stored_codes, "stored", stored.message),
            "codes": stored_codes,
        },
        "pending": {
            "status": pending.status,
            "message": _section_message(pending.status, pending_codes, "pending", pending.message),
            "codes": pending_codes,
        },
        "permanent": {
            "status": permanent.status,
            "message": _section_message(permanent.status, permanent_codes, "permanent", permanent.message),
            "codes": permanent_codes,
        },
        "freeze": freeze,
        "vin": vin,
        "sensors": sensors,
        "distances": distances,
        "standard": standard,
        "warnings": warnings,
        "errors": err,
        "trace": trace or [],
    }
    report["text"] = render_text(report)
    return report


def _code_lines(codes: list[dict]) -> list[str]:
    lines = []
    for c in codes:
        where = f"  [{c['ecu_label']}]" if c.get("ecu") else ""
        lines.append(f"{c['code']}  {c['title']}{where}")
        if c.get("note"):
            lines.append(f"    {c['note']}")
        for check in c.get("checks") or []:
            lines.append(f"    - {check}")
    return lines


def render_text(report: dict) -> str:
    a = report["adapter"]
    lines = [
        "Check-engine report",
        report["when_text"],
    ]
    if report.get("demo"):
        lines.append("SIMULATED CAR. Not a real vehicle.")
    if a.get("version"):
        lines.append(f"Adapter: {a['version']}")
    if a.get("protocol_name"):
        lines.append(f"Protocol: {a['protocol_name']}")
    if a.get("voltage") is not None:
        lines.append(f"Voltage: {a['voltage']:.1f} V. {a.get('voltage_note') or ''}")
    if report.get("vin"):
        lines.append(f"VIN: {report['vin']}")
    if report.get("standard"):
        lines.append(f"OBD standard: {report['standard']}")
    lines.append("")
    mil = report.get("mil")
    if mil is None:
        lines.append("Check engine lamp: not read")
    elif mil.get("on"):
        lines.append(f"Check engine lamp: ON ({mil.get('dtc_count', 0)} emission-related codes in the status byte)")
    else:
        lines.append("Check engine lamp: off")
    d = report.get("distances") or {}
    if d.get("mil_text"):
        lines.append(f"Distance with the lamp on: {d['mil_text']}")
    if d.get("since_clear_text"):
        lines.append(f"Distance since codes were last cleared: {d['since_clear_text']}")
    lines.append("")
    for label, key, intro in (
        ("Stored codes", "stored", "Confirmed faults. These are what turn the light on."),
        ("Pending codes", "pending", "Seen once. Usually the light is still off if this is the only list with a code."),
        ("Permanent codes", "permanent", "Stay after an erase, until the car completes the test and the fault is gone."),
    ):
        section = report[key]
        lines.append(label)
        lines.append(intro)
        if section["codes"]:
            lines.extend(_code_lines(section["codes"]))
        else:
            lines.append(section["message"] or "None.")
        lines.append("")
    fr = report.get("freeze") or {}
    lines.append("Freeze frame")
    if fr.get("dtc"):
        lines.append(f"Stored when {fr['dtc']} set. {fr.get('title') or ''}")
        for s in fr.get("sensors") or []:
            lines.append(f"  {s['label']}: {s['text']}")
    else:
        lines.append(fr.get("message") or "No freeze frame.")
    lines.append("")
    if report.get("sensors"):
        lines.append("Snapshot")
        for s in report["sensors"]:
            extra = f" ({s['hint']})" if s.get("hint") else ""
            lines.append(f"  {s['label']}: {s['text']}{extra}")
        lines.append("")
    if report.get("warnings"):
        lines.append("Notes")
        for w in report["warnings"]:
            if report.get("demo") and w.startswith("This is a simulated"):
                continue
            lines.append(f"- {w}")
        lines.append("")
    if report.get("errors"):
        lines.append("Problems during the read")
        for e in report["errors"]:
            lines.append(f"- {e}")
        lines.append("")
    lines.append("Reading codes does not change the car. Erasing is a separate step and was not done by saving this report.")
    return "\n".join(lines).rstrip() + "\n"
