"""SAE J2012 trouble-code decode and plain-language descriptions.

Generic titles follow the public J2012 naming. Manufacturer-specific numbers
(second digit 1 or 3) are identified as such and not given a guessed meaning.
"""

from __future__ import annotations

import re

_CODE = re.compile(r"^[PCBU][0-9A-F]{4}$")

_SYSTEM = {
    "P": "Powertrain",
    "C": "Chassis",
    "B": "Body",
    "U": "Network",
}

# prefix of the two digits after the letter -> what that generic band covers
_BANDS = {
    "00": "fuel and air metering",
    "01": "fuel and air metering",
    "02": "an injector circuit",
    "03": "ignition or misfire",
    "04": "auxiliary emissions",
    "05": "vehicle speed, idle, or an auxiliary input",
    "06": "the engine computer or an output circuit",
    "07": "the transmission",
    "08": "the transmission",
    "09": "the transmission or a control module",
    "0A": "hybrid propulsion",
    "0B": "the hybrid battery",
    "0C": "hybrid propulsion",
}


def decode_bytes(high: int, low: int) -> str | None:
    """Turn the two bytes of an OBD-II DTC into a code such as P0420.

    Returns None for the empty padding pair 00 00.
    """
    if high == 0 and low == 0:
        return None
    prefix = "PCBU"[(high >> 6) & 0x03]
    digit = (high >> 4) & 0x03
    return f"{prefix}{digit}{high & 0x0F:X}{(low >> 4) & 0x0F:X}{low & 0x0F:X}"


def _add(catalog: dict, code: str, title: str, note: str | None = None, checks: list[str] | None = None) -> None:
    catalog[code] = {"title": title, "note": note, "checks": checks or []}


def _catalog() -> dict:
    c: dict = {}

    def add(code: str, title: str, note: str | None = None, checks: list[str] | None = None) -> None:
        _add(c, code, title, note, checks)

    add("P0010", "Intake camshaft position actuator circuit (bank 1)")
    add(
        "P0011",
        "Intake camshaft timing over-advanced or system performance (bank 1)",
        "The camshaft on bank 1 is not where the computer commanded it to be. Oil that is low, dirty, or the wrong viscosity is a common reason, ahead of the cam phaser itself.",
        [
            "Check the oil level and that the oil is the grade the engine calls for.",
            "If the oil is right and the code returns, the camshaft actuator or its control valve is the next place to look.",
        ],
    )
    add("P0014", "Exhaust camshaft timing over-advanced or system performance (bank 1)")
    add("P0016", "Crankshaft position – camshaft position correlation (bank 1 sensor A)",
        "The crankshaft and camshaft signals do not agree. That can be a sensor, or the timing chain or belt having jumped.",
        [
            "If the engine was just taken apart, think about the timing first.",
            "If it was not, read the cam and crank sensor codes before assuming the chain jumped.",
        ])
    add("P0030", "Upstream oxygen sensor heater control circuit (bank 1 sensor 1)")
    add("P0031", "Upstream oxygen sensor heater control circuit low (bank 1 sensor 1)")
    add("P0036", "Downstream oxygen sensor heater control circuit (bank 1 sensor 2)")
    add("P0037", "Downstream oxygen sensor heater control circuit low (bank 1 sensor 2)")

    add("P0100", "Mass or volume air flow circuit")
    add(
        "P0101",
        "Mass or volume air flow circuit range/performance",
        "The airflow reading does not match how the engine is running. A dirty sensor, a torn intake hose, or a sensor that is failing all do this.",
        ["Inspect the intake hose between the airflow sensor and the throttle for cracks.",
         "The sensing wire is cleaned with electronics cleaner, not with a brush or carb cleaner."],
    )
    add("P0102", "Mass or volume air flow circuit low")
    add("P0103", "Mass or volume air flow circuit high")
    add("P0106", "Manifold absolute pressure circuit range/performance")
    add("P0107", "Manifold absolute pressure circuit low")
    add("P0108", "Manifold absolute pressure circuit high")
    add("P0110", "Intake air temperature circuit")
    add("P0112", "Intake air temperature circuit low")
    add(
        "P0113",
        "Intake air temperature circuit high",
        "The intake-air temperature reading is open-circuit high, which usually means the sensor is unplugged or the signal wire is broken, not that the air is actually that hot.",
    )
    add("P0115", "Engine coolant temperature circuit")
    add("P0116", "Engine coolant temperature circuit range/performance")
    add("P0117", "Engine coolant temperature circuit low")
    add(
        "P0118",
        "Engine coolant temperature circuit high",
        "The coolant sensor is reading open-circuit high. The engine may stay in a cold-start fuel map. Check the connector and the sensor before anything else.",
    )
    add("P0120", "Throttle position sensor circuit")
    add("P0121", "Throttle position sensor circuit range/performance")
    add("P0122", "Throttle position sensor circuit low")
    add("P0123", "Throttle position sensor circuit high")
    add("P0125", "Insufficient coolant temperature for closed loop")
    add(
        "P0128",
        "Coolant thermostat temperature below the regulating temperature",
        "The engine is not warming up as fast as it should. A thermostat stuck open is the usual cause. Low coolant can do it too. The code is not, by itself, a sign of a failing engine.",
        ["Check the coolant level when the engine is cold.",
         "If the upper hose stays cool on a long drive and the heater is weak, the thermostat is the likely part."],
    )

    o2_note_up = (
        "Sensor 1 is the oxygen sensor upstream of the catalytic converter, the one the computer uses to trim fuel. "
        "Bank 1 is the side of the engine with cylinder 1."
    )
    o2_note_down = (
        "Sensor 2 is the oxygen sensor downstream of the catalytic converter. The computer uses it to judge the converter, "
        "not to trim fuel moment to moment. Bank 1 is the side with cylinder 1."
    )
    for code, title, note in (
        ("P0130", "Oxygen sensor circuit (bank 1 sensor 1)", o2_note_up),
        ("P0131", "Oxygen sensor circuit low voltage (bank 1 sensor 1)", o2_note_up),
        ("P0132", "Oxygen sensor circuit high voltage (bank 1 sensor 1)", o2_note_up),
        ("P0133", "Oxygen sensor circuit slow response (bank 1 sensor 1)", o2_note_up),
        ("P0134", "Oxygen sensor circuit no activity (bank 1 sensor 1)", o2_note_up),
        ("P0135", "Oxygen sensor heater circuit (bank 1 sensor 1)",
         "The heater in the upstream oxygen sensor on bank 1 is open or shorted. The sensor then stays cold and the computer cannot go into closed-loop fuel control."),
        ("P0136", "Oxygen sensor circuit (bank 1 sensor 2)", o2_note_down),
        ("P0137", "Oxygen sensor circuit low voltage (bank 1 sensor 2)", o2_note_down),
        ("P0138", "Oxygen sensor circuit high voltage (bank 1 sensor 2)", o2_note_down),
        ("P0139", "Oxygen sensor circuit slow response (bank 1 sensor 2)", o2_note_down),
        ("P0140", "Oxygen sensor circuit no activity (bank 1 sensor 2)", o2_note_down),
        ("P0141", "Oxygen sensor heater circuit (bank 1 sensor 2)",
         "The heater in the downstream oxygen sensor on bank 1 is open or shorted."),
        ("P0150", "Oxygen sensor circuit (bank 2 sensor 1)", "Bank 2 is the side opposite cylinder 1. Sensor 1 is upstream of that bank's converter."),
        ("P0151", "Oxygen sensor circuit low voltage (bank 2 sensor 1)", None),
        ("P0152", "Oxygen sensor circuit high voltage (bank 2 sensor 1)", None),
        ("P0153", "Oxygen sensor circuit slow response (bank 2 sensor 1)", None),
        ("P0154", "Oxygen sensor circuit no activity (bank 2 sensor 1)", None),
        ("P0155", "Oxygen sensor heater circuit (bank 2 sensor 1)", None),
        ("P0156", "Oxygen sensor circuit (bank 2 sensor 2)", None),
        ("P0157", "Oxygen sensor circuit low voltage (bank 2 sensor 2)", None),
        ("P0158", "Oxygen sensor circuit high voltage (bank 2 sensor 2)", None),
        ("P0159", "Oxygen sensor circuit slow response (bank 2 sensor 2)", None),
        ("P0160", "Oxygen sensor circuit no activity (bank 2 sensor 2)", None),
        ("P0161", "Oxygen sensor heater circuit (bank 2 sensor 2)", None),
    ):
        add(code, title, note)

    add("P0170", "Fuel trim malfunction (bank 1)")
    add(
        "P0171",
        "System too lean (bank 1)",
        "Bank 1 is running with more air than the computer can correct by adding fuel. Bank 1 is the side with cylinder 1. Extra air that the meter never saw, or less fuel than the computer commanded, are the two usual causes.",
        [
            "Look at long-term fuel trim. A large positive number means the computer is adding fuel and agrees with this code.",
            "Inspect the intake hose after the airflow sensor, the vacuum lines, and the PCV hose.",
            "A dirty mass-airflow sensor, a weak pump, or low fuel pressure can do the same thing.",
        ],
    )
    add(
        "P0172",
        "System too rich (bank 1)",
        "Bank 1 is running richer than the computer can correct by pulling fuel. A leaking injector, a stuck-open purge valve, or a sensor reading too little air will do it.",
        ["Long-term fuel trim will usually be a large negative number.",
         "Check for a purge valve that does not close, and for fuel pressure that stays high after the engine stops."],
    )
    add(
        "P0174",
        "System too lean (bank 2)",
        "The same lean condition as P0171, on bank 2, the side opposite cylinder 1. If both banks are lean together, look for something shared: the airflow sensor, fuel pressure, or a vacuum leak that affects the whole engine.",
    )
    add("P0175", "System too rich (bank 2)",
        "The same rich condition as P0172, on bank 2. Both banks rich at once points at a shared cause rather than one injector.")

    add("P0200", "Injector circuit")
    for n in range(1, 13):
        add(f"P02{n:02d}", f"Injector circuit, cylinder {n}",
            "The computer is not seeing a normal circuit on this injector. It can be the injector, the connector, or the wire." if n == 1 else None)

    add(
        "P0300",
        "Random or multiple cylinder misfire",
        "Misfires are showing up on more than one cylinder, or the computer cannot pin them to one. Unburned fuel from a misfire can overheat the catalytic converter, so it is worth finding the cause before a long drive.",
        [
            "A single-cylinder code stored with this one points at that cylinder's plug, coil, or injector.",
            "A lean code stored with it points at a vacuum leak or low fuel pressure, which misfires more than one cylinder.",
            "Worn plugs and coils are the ordinary causes when there is no lean code.",
        ],
    )
    for n in range(1, 13):
        add(
            f"P03{n:02d}",
            f"Cylinder {n} misfire",
            "The computer counted enough misfires on this cylinder to store a code. Unburned fuel can overheat the catalytic converter, so it is worth finding the cause before a long drive.",
            [
                "Swap the ignition coil with another cylinder and read the codes again. If the misfire moves, the coil moved with it.",
                "If it stays, try the spark plug the same way. If it still stays, think about the injector and compression on that cylinder.",
                "Cylinder 1 is whichever cylinder the manufacturer numbers as 1. That is not always the one at the front.",
            ] if n <= 8 else None,
        )

    add("P0320", "Ignition or distributor engine-speed input circuit")
    add("P0325", "Knock sensor 1 circuit (bank 1)",
        "The knock sensor circuit is open, shorted, or implausible. A failed sensor, a broken connector, or a sensor that is loose in the block all show up here. The computer may retard timing and the engine will feel down on power.")
    add("P0335", "Crankshaft position sensor A circuit",
        "The computer is losing the crankshaft signal. The engine may crank and not start, or stall. The sensor, the tone ring, and the wiring are the circuit.",
        ["If the engine still runs, watch whether the code returns as soon as the engine gets hot. Heat-related failures of this sensor are common.",
         "Do not confuse this with a misfire code. A dead crank signal stops the engine rather than making one cylinder stumble."])
    add("P0336", "Crankshaft position sensor A circuit range/performance")
    add("P0340", "Camshaft position sensor A circuit (bank 1)",
        "The camshaft position signal on bank 1 is missing. Some engines still run from the crank signal alone, with a hard start or no start the next time.")
    add("P0341", "Camshaft position sensor A circuit range/performance (bank 1)")
    add("P0345", "Camshaft position sensor A circuit (bank 2)")

    for n in range(1, 13):
        add(f"P0{350 + n}", f"Ignition coil circuit, cylinder {n}")

    add("P0400", "Exhaust gas recirculation flow")
    add(
        "P0401",
        "Exhaust gas recirculation flow insufficient",
        "The computer commanded EGR and did not see the flow it expected. On older engines the passages plug with carbon. Many engines made in the last decade have no EGR valve, and this code is uncommon on them.",
    )
    add("P0402", "Exhaust gas recirculation flow excessive")
    add("P0403", "Exhaust gas recirculation control circuit")
    add("P0404", "Exhaust gas recirculation circuit range/performance")
    add("P0405", "Exhaust gas recirculation sensor circuit low")
    add("P0406", "Exhaust gas recirculation sensor circuit high")
    add("P0411", "Secondary air injection incorrect flow")
    add(
        "P0420",
        "Catalyst system efficiency below threshold (bank 1)",
        "The catalytic converter on bank 1 is not cleaning the exhaust as well as the computer expects. Bank 1 is the side with cylinder 1. A tired converter does this. So do an exhaust leak, a misfire, and an upstream oxygen sensor that has gone lazy.",
        [
            "If a misfire or a lean code is also set, sort that out first. Either one makes a good converter look failed.",
            "Listen and feel for an exhaust leak between the engine and the downstream oxygen sensor.",
            "The upstream oxygen sensor should switch. The downstream one should hold relatively steady once the converter is hot.",
        ],
    )
    add(
        "P0430",
        "Catalyst system efficiency below threshold (bank 2)",
        "The same catalyst judgment as P0420, on bank 2. If both P0420 and P0430 are stored and there is also a misfire or a rich/lean code, fix that before condemning two converters.",
    )
    add("P0440", "Evaporative emission system",
        "The vapor system that keeps fuel-tank fumes out of the air has a fault the computer could not narrow further. Start with the gas cap, then the purge valve and the vent valve.")
    add("P0441", "Evaporative emission system incorrect purge flow",
        "The purge valve is flowing when it should be shut, or not flowing when it is commanded open.")
    add(
        "P0442",
        "Evaporative emission system leak detected (small leak)",
        "A small leak in the fuel-vapor system. The gas cap is the first thing to check.",
        ["Remove the cap, look at the rubber seal, and click it back on until it ratchets.",
         "If the code returns after a few drive cycles, the leak is a hose, the vent valve, or the purge valve, not the cap."],
    )
    add("P0443", "Evaporative emission system purge valve circuit")
    add("P0446", "Evaporative emission system vent control circuit",
        "The vent valve that lets the tank breathe during a leak test has an electrical fault, or it is stuck. A spider nest in the vent hose is a common reason this code appears after the car has been parked.")
    add("P0449", "Evaporative emission system vent valve circuit")
    add(
        "P0455",
        "Evaporative emission system leak detected (large leak)",
        "A large leak in the vapor system. A cap left off, a cap with a torn seal, or a vapor hose that has come off the canister all set this.",
        ["Put the cap on until it clicks. If the cap was already tight, look for a disconnected hose near the canister."],
    )
    add("P0456", "Evaporative emission system leak detected (very small leak)",
        "A pinhole leak in the vapor system. The cap seal is still the first check. After that it is often a hardened hose or the vent valve, and it can take a smoke test to find.")
    add(
        "P0457",
        "Evaporative emission system leak detected (fuel cap loose or off)",
        "The computer thinks the fuel cap is loose, missing, or no longer sealing.",
        ["Tighten the cap until it clicks. The light often needs a few drive cycles to turn itself off after the cap is right."],
    )
    add("P0463", "Fuel level sensor circuit high")
    add("P0480", "Cooling fan control circuit")
    add("P0496", "Evaporative emission system high purge flow",
        "Purge flow is present when the valve should be shut. A purge valve that does not seal is the usual part.")
    add("P0500", "Vehicle speed sensor")
    add("P0505", "Idle air control system")
    add("P0506", "Idle speed lower than expected",
        "The engine idles slower than the computer can correct. Carbon in the throttle body and a throttle plate that does not settle are common on drive-by-wire engines.")
    add(
        "P0507",
        "Idle speed higher than expected",
        "The engine idles faster than the computer can bring down. A vacuum leak or a dirty throttle body that the computer has to open further are the usual causes. It often shows up together with a lean code.",
    )
    add("P0520", "Engine oil pressure sensor or switch circuit",
        "This is the oil-pressure sensor circuit, not a measurement of oil pressure itself. If the oil-pressure gauge or the red oil light is also unhappy, stop the engine and check the oil before driving.")
    add("P0562", "System voltage low",
        "The computer saw system voltage below what it expects. A weak battery, a slipping belt, or an alternator that is not charging will set this, and low voltage sets false codes in other sensors.",
        ["If the battery light is on, or the adapter voltage stays under about 13 V with the engine running, check the charging system before replacing sensors."])
    add("P0563", "System voltage high",
        "System voltage is high. An alternator that is overcharging can damage modules. Worth checking before a long drive.")
    add("P0600", "Serial communication link")
    add("P0601", "Internal control module memory check sum")
    add("P0606", "Engine control module processor",
        "The engine computer failed its own processor check. Low voltage and a poor ground set this sometimes. If voltage is healthy and the code returns, the module is suspect.")
    add("P0620", "Generator control circuit")
    add(
        "P0700",
        "Transmission control system, request for the check-engine light",
        "The transmission controller asked the engine controller to turn the light on. The useful code is the transmission's own code, which should appear in this same list if that module answered. P0700 by itself only says the transmission wants attention.",
        ["If no other transmission code is listed, the transmission module did not answer this generic request. A transmission-capable scanner is the next step."],
    )
    add("P0715", "Input or turbine speed sensor circuit",
        "The transmission is losing its input-speed signal. Shifts may be harsh or the transmission may stay in one gear.")
    add("P0720", "Output speed sensor circuit",
        "The transmission is losing its output-speed signal. Speedometer faults and odd shifting come with it.")
    add("P0730", "Incorrect gear ratio")
    add("P0741", "Torque converter clutch circuit performance or stuck off",
        "The lock-up clutch in the torque converter is not engaging the way the computer commanded. Fluid condition and the converter clutch solenoid are the usual causes. The transmission runs warmer without lock-up.")
    add("P0750", "Shift solenoid A")
    add("P0841", "Transmission fluid pressure sensor A range/performance")

    add(
        "P0A7F",
        "Hybrid battery pack deterioration",
        "The high-voltage hybrid battery is reporting that it has deteriorated. Service on that pack is not an OBD-II job.",
    )
    add(
        "P0A80",
        "Replace hybrid battery pack",
        "The hybrid system is requesting replacement of the high-voltage battery pack. That pack is high voltage. This reader will not, and should not, walk through opening it.",
    )

    add("P2096", "Post-catalyst fuel trim system too lean (bank 1)",
        "The downstream oxygen sensor says bank 1 is lean, after the converter. An exhaust leak ahead of that sensor is a common cause, and so is a converter that is no longer doing its job.")
    add("P2097", "Post-catalyst fuel trim system too rich (bank 1)")
    add("P2101", "Throttle actuator control motor circuit range/performance")
    add("P2111", "Throttle actuator control system stuck open",
        "The electronic throttle is not closing. The engine may idle high or the car may go into a reduced-power mode.")
    add("P2112", "Throttle actuator control system stuck closed",
        "The electronic throttle is not opening. Expect very low power or a no-start.")
    add("P2122", "Throttle or pedal position sensor D circuit low")
    add("P2135", "Throttle position sensor A and B voltage correlation",
        "The two throttle-position tracks disagree. The throttle body and its connector are the usual cause, and the car often drops into a limp mode.")
    add("P2138", "Pedal position sensor D and E voltage correlation")
    add(
        "P2187",
        "System too lean at idle (bank 1)",
        "Bank 1 goes lean when the throttle is closed. A vacuum leak shows up this way more clearly than it does under load, because the leak is a larger share of the air at idle.",
    )
    add("P2195", "Oxygen sensor signal stuck lean (bank 1 sensor 1)",
        "The upstream oxygen sensor on bank 1 is stuck reading lean. It may be the sensor, or the engine may actually be lean. Compare it with the fuel trims before replacing the sensor.")
    add("P2196", "Oxygen sensor signal stuck rich (bank 1 sensor 1)")
    add("P2270", "Oxygen sensor signal stuck lean (bank 1 sensor 2)")
    add("P2271", "Oxygen sensor signal stuck rich (bank 1 sensor 2)")
    add("P2401", "Evaporative leak detection pump control circuit low")
    add("P2422", "Evaporative vent valve stuck closed")
    add("P2459", "Diesel particulate filter regeneration frequency")
    add(
        "P2463",
        "Diesel particulate filter restriction, soot accumulation",
        "The diesel particulate filter is loaded with soot. The car needs a successful regeneration, or the filter is restricted enough that regeneration cannot clear it. This is a diesel aftertreatment code, not a gasoline catalyst code.",
    )

    add("U0073", "Control module communication bus off",
        "A module dropped off the car's internal network. A low battery and a poor ground do this often. It can light the check-engine lamp even though nothing is wrong with the engine itself.")
    add("U0100", "Lost communication with the engine control module",
        "Some module lost contact with the engine computer. If this reader is talking to the engine computer right now, another module is the one that stored the code.")
    add("U0101", "Lost communication with the transmission control module",
        "The transmission controller is not answering the network. P0700 often appears with it.")
    add("U0121", "Lost communication with the anti-lock brake module")
    add("U0140", "Lost communication with the body control module")
    return c


CATALOG = _catalog()


def lookup(code: str) -> dict:
    """Describe a code. Unknown codes still get an honest scope and band."""
    code = (code or "").upper().strip()
    if not _CODE.match(code):
        return {
            "code": code,
            "title": "Unrecognized code",
            "system": "Unknown",
            "scope": "",
            "note": None,
            "checks": [],
        }
    system = _SYSTEM[code[0]]
    generic = code[1] in "02"
    scope = "Generic" if generic else "Manufacturer-specific"
    known = CATALOG.get(code)
    if known:
        return {
            "code": code,
            "title": known["title"],
            "system": system,
            "scope": scope,
            "note": known.get("note"),
            "checks": list(known.get("checks") or []),
        }
    if not generic:
        return {
            "code": code,
            "title": "Manufacturer-specific code",
            "system": system,
            "scope": scope,
            "note": (
                "The second digit is 1 or 3, so this number was assigned by the company that built the car. "
                "The same code can mean different things on different makes. Match it to the make before replacing any part."
            ),
            "checks": [],
        }
    band = _BANDS.get(code[1:3].upper())
    if code[0] == "P" and band:
        title = f"Generic code in the {band} range"
    elif code[0] == "P":
        title = "Generic powertrain code"
    elif code[0] == "C":
        title = "Generic chassis code"
    elif code[0] == "B":
        title = "Generic body code"
    else:
        title = "Generic network code"
    note = None
    if code[0] == "C":
        note = "Chassis codes usually light the ABS or stability lamp rather than the check-engine lamp."
    elif code[0] == "B":
        note = "Body codes usually do not turn on the check-engine lamp."
    elif code[0] == "U":
        note = "Network codes mean one module stopped hearing another. A low battery or a bad ground is a common reason."
    return {
        "code": code,
        "title": title,
        "system": system,
        "scope": scope,
        "note": note,
        "checks": [],
    }
