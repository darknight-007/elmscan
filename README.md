# ElmScan check-engine reader

Local page for an ElmScan 5 Bluetooth adapter. It reads the check-engine lamp,
stored codes, pending codes, permanent codes, the freeze frame, and a short
snapshot of engine data. It talks to the adapter on this computer. It does
not send anything off the machine.

The adapter is an ELM327. Bluetooth name `ScanTool.net-` plus four digits,
PIN `1234`, serial channel 1, 38400 or 9600 baud. It is powered by the car,
not by the computer.

```
python3 app.py
```

Open http://127.0.0.1:8765/

Ignition ON (the engine can stay off to read codes). Scan, choose the
ScanTool device, then read. The serial cable that came with the unit also
works, as a USB serial port.

`Simulated car` runs the whole page with no adapter: lamp on, P0420, P0171,
a pending P0301, and a permanent P0420 that survives an erase.

Erasing turns the light off and clears stored codes, pending codes, the freeze
frame, and the inspection monitors. Permanent codes stay until the car
finishes the test that failed. Reports are written to `reports/` and can
contain a VIN.

```
python3 test_decode.py
```

`reports/` is gitignored. A saved report can contain a VIN.
