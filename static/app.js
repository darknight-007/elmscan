"use strict";

let connected = false;
let demo = false;
let report = null;
let busy = false;
let liveOn = false;
let liveTimer = null;
let liveBusy = false;

function el(tag, props, kids) {
  const node = document.createElement(tag);
  Object.keys(props || {}).forEach((key) => {
    const value = props[key];
    if (value == null) return;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else node.setAttribute(key, value);
  });
  (kids || []).forEach((kid) => {
    if (kid == null || kid === false) return;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  });
  return node;
}

function setStatus(text) {
  document.getElementById("status").textContent = text || "";
}

function showError(text) {
  const node = document.getElementById("error");
  if (!text) {
    node.hidden = true;
    node.textContent = "";
    return;
  }
  node.hidden = false;
  node.textContent = text;
}

function appendLog(cmd, response) {
  const log = document.getElementById("raw-log");
  log.textContent += (log.textContent ? "\n" : "") + "> " + cmd + "\n" + response + "\n";
  log.scrollTop = log.scrollHeight;
}

async function apiGet(path) {
  const res = await fetch(path);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

async function guard(fn) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  document.body.setAttribute("aria-busy", "true");
  showError("");
  try {
    await fn();
  } catch (err) {
    showError(err.message || String(err));
  } finally {
    busy = false;
    document.body.classList.remove("busy");
    document.body.removeAttribute("aria-busy");
  }
}

function pillText(info, isDemo) {
  if (!info) return "Not connected";
  if (isDemo) return "Simulated car";
  const bits = ["Connected"];
  if (info.version) bits.push(info.version);
  if (info.baud) bits.push(info.baud + " baud");
  if (info.vehicle === false) bits.push("car not answering");
  return bits.join(" · ");
}

function applySession(session) {
  connected = !!session.connected;
  demo = !!session.demo;
  document.getElementById("pill").textContent = pillText(session.info, demo);
  if (session.info && session.info.vehicle === false && session.info.vehicle_error) {
    showError(session.info.vehicle_error);
  }
}

async function refreshPorts(selectPath) {
  const data = await apiGet("/api/ports");
  const select = document.getElementById("port");
  select.replaceChildren();
  if (!data.ports.length) {
    select.append(el("option", { value: "", text: "No serial port found" }));
  }
  data.ports.forEach((port) => {
    select.append(el("option", { value: port.path, text: port.label + " — " + port.path }));
  });
  if (selectPath) select.value = selectPath;
}

function chosenPort() {
  const custom = document.getElementById("port-custom").value.trim();
  return custom || document.getElementById("port").value;
}

function renderDevices(devices) {
  const list = document.getElementById("devices");
  list.replaceChildren();
  if (!devices.length) {
    list.append(el("p", {
      class: "muted",
      text: "No devices found. The ElmScan is powered by the car, so the ignition has to be on. It usually advertises as ScanTool.net followed by four digits.",
    }));
    return;
  }
  devices.forEach((device) => {
    const button = el("button", { type: "button", class: "secondary", text: "Use this adapter" });
    button.addEventListener("click", () => guard(() => useDevice(device.mac)));
    list.append(el("div", { class: "device" }, [
      el("div", {}, [
        el("strong", { text: device.name || "Unnamed device" }),
        el("div", { class: "muted", text: device.mac + (device.rssi != null ? " · " + device.rssi + " dBm" : "") }),
        device.likely ? el("div", { class: "tag", text: "Looks like an OBD adapter" }) : null,
      ]),
      button,
    ]));
  });
}

async function useDevice(mac) {
  setStatus("Pairing. The ElmScan PIN is 1234. This can take 20 seconds.");
  const prepared = await apiPost("/api/bluetooth/prepare", {
    mac: mac,
    pin: document.getElementById("pin").value.trim() || "1234",
    channel: Number(document.getElementById("channel").value || "1"),
  });
  document.getElementById("port-custom").value = prepared.port;
  await refreshPorts(prepared.port);
  setStatus(prepared.message);
  await connectPort(prepared.port);
}

async function connectPort(port) {
  setStatus("Opening the adapter. The first answer can take 20 seconds.");
  const data = await apiPost("/api/connect", {
    port: port,
    baud: Number(document.getElementById("baud").value),
    protocol: document.getElementById("protocol").value,
  });
  connected = true;
  demo = false;
  document.getElementById("pill").textContent = pillText(data.info, false);
  (data.info.trace || []).forEach((line) => appendLog(line.cmd, line.response));
  if (data.info.vehicle) {
    await diagnose();
  } else {
    showError(data.info.vehicle_error || "The adapter answered, but the car did not.");
  }
}

async function connectChosen() {
  const port = chosenPort();
  if (!port) throw new Error("Choose a serial port, or pair the adapter first.");
  await connectPort(port);
}

async function startDemo() {
  stopLive();
  setStatus("Opening a simulated car.");
  const data = await apiPost("/api/demo", {});
  applySession({ connected: true, demo: true, info: data.info });
  await diagnose();
}

async function disconnect() {
  stopLive();
  await apiPost("/api/disconnect", {});
  connected = false;
  demo = false;
  document.getElementById("pill").textContent = "Not connected";
  setStatus("Disconnected. The last report is still on this page.");
}

async function diagnose() {
  stopLive();
  setStatus("Reading the car. The first read can take 20 seconds while the adapter finds the protocol.");
  const res = await fetch("/api/diagnose", { method: "POST" });
  const type = res.headers.get("content-type") || "";
  if (!res.ok || !type.includes("ndjson")) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = body.error || message;
    } catch (err) { /* the body was not JSON */ }
    throw new Error(message);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let got = false;
  while (true) {
    const step = await reader.read();
    if (step.done) break;
    buffer += decoder.decode(step.value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, cut).trim();
      buffer = buffer.slice(cut + 1);
      if (!line) continue;
      const msg = JSON.parse(line);
      if (msg.event === "status") setStatus(msg.message);
      if (msg.event === "error") throw new Error(msg.message);
      if (msg.event === "report") {
        got = true;
        report = msg.report;
        renderReport(report);
        (report.trace || []).forEach((item) => appendLog(item.cmd, item.response));
        setStatus(report.saved ? "Read complete. Saved " + report.saved + "." : "Read complete.");
      }
    }
  }
  if (buffer.trim()) {
    const msg = JSON.parse(buffer.trim());
    if (msg.event === "error") throw new Error(msg.message);
    if (msg.event === "report") {
      got = true;
      report = msg.report;
      renderReport(report);
      setStatus(report.saved ? "Read complete. Saved " + report.saved + "." : "Read complete.");
    }
  }
  if (!got) throw new Error("The read ended without a report.");
}

function monitorState(monitor) {
  if (!monitor.supported) return { class: "absent", text: "Not on this car" };
  if (monitor.complete) return { class: "ready", text: "Ready" };
  return { class: "not-ready", text: "Not ready" };
}

function codeBlock(item) {
  return el("article", { class: "code" }, [
    el("div", {}, [
      el("p", { class: "code-no", text: item.code }),
      item.ecu ? el("p", { class: "scope", text: item.ecu_label }) : null,
    ]),
    el("div", {}, [
      el("p", { class: "code-title", text: item.title }),
      el("p", { class: "scope", text: [item.system, item.scope].filter(Boolean).join(" · ") }),
      item.note ? el("p", { class: "note", text: item.note }) : null,
      item.checks && item.checks.length
        ? el("ul", { class: "checks" }, item.checks.map((line) => el("li", { text: line })))
        : null,
    ]),
  ]);
}

function codeGroup(title, intro, section) {
  const kids = [
    el("h3", { text: title }),
    el("p", { class: "intro", text: intro }),
  ];
  if (section.codes && section.codes.length) {
    section.codes.forEach((item) => kids.push(codeBlock(item)));
  } else {
    kids.push(el("p", { text: section.message || "None." }));
  }
  return el("section", { class: "group" }, kids);
}

function sensorGrid(sensors) {
  return (sensors || []).map((sensor) => el("div", { class: "sensor" }, [
    el("p", { class: "name", text: sensor.label }),
    el("p", { class: "value", text: sensor.text }),
    sensor.hint ? el("p", { class: "hint", text: sensor.hint }) : null,
  ]));
}

function renderReport(data) {
  const root = document.getElementById("report");
  const milOn = data.mil && data.mil.on;
  const tally = (block, name) => {
    if (!block || block.status !== "ok") return name + " not reported";
    return (block.codes || []).length + " " + name;
  };
  const counts = [tally(data.stored, "stored"), tally(data.pending, "pending"), tally(data.permanent, "permanent")].join(" · ");
  const lampClass = data.mil ? (milOn ? "lamp on" : "lamp off") : "lamp";
  const lampText = !data.mil ? "No answer from the car" : (milOn ? "On" : "Off");

  const head = el("div", { class: lampClass }, [
    el("span", { class: "bulb", "aria-hidden": "true" }),
    el("div", {}, [
      el("p", { class: "kicker", text: "Check engine" }),
      el("h2", { id: "lamp-text", text: lampText }),
      el("p", { class: "sub", text: data.when_text + " · " + counts }),
    ]),
  ]);

  const adapter = data.adapter || {};
  const meta = el("dl", { class: "meta" }, [
    el("div", {}, [el("dt", { text: "Protocol" }), el("dd", { text: adapter.protocol_name || "—" })]),
    el("div", {}, [el("dt", { text: "Voltage" }), el("dd", { text: adapter.voltage == null ? "—" : adapter.voltage.toFixed(1) + " V" })]),
    el("div", {}, [el("dt", { text: "VIN" }), el("dd", { text: data.vin || "Not reported" })]),
  ]);
  if (adapter.voltage_note) meta.append(el("div", { class: "wide" }, [el("dt", { text: "What the voltage means" }), el("dd", { text: adapter.voltage_note })]));
  const distances = data.distances || {};
  if (distances.mil_text) meta.append(el("div", {}, [el("dt", { text: "Distance with the lamp on" }), el("dd", { text: distances.mil_text })]));
  if (distances.since_clear_text) meta.append(el("div", {}, [el("dt", { text: "Distance since codes were cleared" }), el("dd", { text: distances.since_clear_text })]));
  if (data.standard) meta.append(el("div", {}, [el("dt", { text: "OBD standard" }), el("dd", { text: data.standard })]));

  const notes = el("div", {});
  (data.warnings || []).forEach((text, index) => {
    notes.append(el("p", { class: data.demo && index === 0 ? "sim" : "warning", text: text }));
  });
  (data.errors || []).forEach((text) => notes.append(el("p", { class: "problem", text: text })));

  const freeze = data.freeze || {};
  const freezeBlock = el("section", { class: "group" }, [
    el("h3", { text: "When the code set" }),
    el("p", { class: "intro", text: "Freeze frame. The readings the computer saved at the moment it stored the fault." }),
  ]);
  if (freeze.dtc) {
    freezeBlock.append(el("p", {}, [
      el("span", { class: "code-no", text: freeze.dtc + " " }),
      freeze.title || "",
    ]));
    freezeBlock.append(el("div", { class: "sensors" }, sensorGrid(freeze.sensors)));
  } else {
    freezeBlock.append(el("p", { text: freeze.message || "No freeze frame is stored." }));
  }

  let readiness = null;
  if (data.readiness && data.readiness.monitors) {
    const kind = data.readiness.ignition === "compression" ? "Diesel monitors" : "Gasoline monitors";
    const table = el("table", { class: "monitors" }, [
      el("thead", {}, [el("tr", {}, [el("th", { text: "Monitor" }), el("th", { text: "State" })])]),
      el("tbody", {}, data.readiness.monitors.map((monitor) => {
        const state = monitorState(monitor);
        return el("tr", {}, [
          el("td", { text: monitor.name }),
          el("td", { class: state.class, text: state.text }),
        ]);
      })),
    ]);
    readiness = el("section", { class: "group" }, [
      el("h3", { text: "Inspection readiness" }),
      el("p", { class: "intro", text: kind + ". Not ready means the car has not finished that self-test since the codes were last cleared. It is not, by itself, a fault." }),
      table,
    ]);
  }

  const snapshot = el("section", { class: "group" }, [
    el("h3", { text: "At the moment of this read" }),
    (data.sensors || []).length
      ? el("div", { class: "sensors" }, sensorGrid(data.sensors))
      : el("p", { text: "No sensor snapshot. The engine can be off and still give codes. Start it for live data." }),
  ]);

  const copy = el("button", { type: "button", id: "copy-button", text: "Copy report" });
  copy.addEventListener("click", () => guard(copyReport));
  const textFile = el("button", { type: "button", text: "Download text" });
  textFile.addEventListener("click", () => downloadReport("txt", data.text, "text/plain"));
  const jsonFile = el("button", { type: "button", text: "Download JSON" });
  jsonFile.addEventListener("click", () => downloadReport("json", JSON.stringify(data, null, 2), "application/json"));
  const clear = el("button", { type: "button", id: "clear-button", class: "danger", text: "Erase stored codes" });
  clear.addEventListener("click", openClear);

  const plain = el("details", {}, [
    el("summary", { text: "Plain-text report" }),
    el("pre", { id: "report-text", text: data.text }),
  ]);

  const actions = el("div", { class: "report-actions" }, [copy, textFile, jsonFile, clear]);
  root.replaceChildren(...[
    head, meta, notes,
    codeGroup("Stored", "Confirmed faults. These are what turn the light on.", data.stored),
    codeGroup("Pending", "Seen once. The light is usually still off when this is the only list with a code.", data.pending),
    codeGroup("Permanent", "Stay after an erase, until the car finishes the test and the fault is gone.", data.permanent),
    freezeBlock, readiness, snapshot, actions, plain,
  ].filter(Boolean));
}

function renderLive(data) {
  const grid = document.getElementById("live-grid");
  grid.replaceChildren(...sensorGrid(data.sensors || []));
  if (!data.sensors || !data.sensors.length) {
    grid.append(el("p", { class: "muted", text: "The car did not return live data. The ignition needs to be on, and for most of these the engine needs to be running." }));
  }
}

function downloadReport(ext, content, type) {
  const stamp = (report && report.when ? report.when : "report").replace(/[:]/g, "");
  const blob = new Blob([content], { type: type });
  const url = URL.createObjectURL(blob);
  const link = el("a", { href: url, download: "check-engine-" + stamp + "." + ext });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

async function copyReport() {
  const text = report ? report.text : "";
  try {
    await navigator.clipboard.writeText(text);
    setStatus("Copied the report.");
  } catch (err) {
    const pre = document.getElementById("report-text");
    if (pre) pre.parentElement.open = true;
    setStatus("Clipboard permission was denied. The plain-text report is open below.");
  }
}

function openClear() {
  if (!report) return;
  const list = document.getElementById("clear-list");
  list.replaceChildren();
  const lines = []
    .concat(report.stored.codes || [], report.pending.codes || [])
    .map((item) => item.code + "  " + item.title);
  if (!lines.length) {
    list.append(el("li", { text: "No stored or pending codes were on the last read. Permanent codes are not erased either way." }));
  } else {
    lines.forEach((line) => list.append(el("li", { text: line })));
  }
  document.getElementById("clear-dialog").showModal();
}

async function confirmClear() {
  stopLive();
  document.getElementById("clear-dialog").close();
  setStatus("Asking the car to erase stored codes.");
  const result = await apiPost("/api/clear", {});
  setStatus(result.message || (result.ok ? "Erase confirmed." : "The car did not confirm the erase."));
  if (!result.ok) showError(result.message || "The car did not confirm the erase.");
  await diagnose();
}

function stopLive() {
  if (liveTimer) clearInterval(liveTimer);
  liveTimer = null;
  liveOn = false;
  const button = document.getElementById("live-button");
  if (button) button.textContent = "Start live data";
}

async function pollLive() {
  if (liveBusy || !liveOn) return;
  liveBusy = true;
  try {
    const res = await fetch("/api/live", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      if (res.status !== 409) {
        stopLive();
        showError(data.error || "Live data stopped.");
      }
      return;
    }
    renderLive(data);
  } catch (err) {
    stopLive();
    showError(err.message || String(err));
  } finally {
    liveBusy = false;
  }
}

async function toggleLive() {
  if (liveOn) {
    stopLive();
    setStatus("Live data stopped.");
    return;
  }
  if (!connected) throw new Error("Connect the adapter, or open the simulated car, before reading live data.");
  liveOn = true;
  document.getElementById("live-button").textContent = "Stop live data";
  setStatus("Reading live data.");
  await pollLive();
  if (liveOn) liveTimer = setInterval(pollLive, 1000);
}

async function sendRaw(event) {
  event.preventDefault();
  const input = document.getElementById("raw-cmd");
  const cmd = input.value.trim();
  if (!cmd) return;
  const data = await apiPost("/api/command", { cmd: cmd });
  appendLog(data.cmd, data.response);
  input.value = "";
}

async function scan() {
  setStatus("Scanning. Leave the ignition on. This takes about 8 seconds.");
  const data = await apiPost("/api/bluetooth/scan", { seconds: 8 });
  if (!data.ok) throw new Error(data.error || "Bluetooth scan failed.");
  renderDevices(data.devices || []);
  setStatus(data.devices && data.devices.length ? "Scan finished." : "Scan finished. Nothing was advertising.");
}

async function boot() {
  try {
    await refreshPorts();
  } catch (err) {
    showError(err.message);
  }
  try {
    const session = await apiGet("/api/session");
    if (session.connected) {
      applySession(session);
      if (session.report) {
        report = session.report;
        renderReport(report);
      }
      return;
    }
  } catch (err) {
    showError(err.message);
    return;
  }
  if (new URLSearchParams(location.search).get("demo") === "1") {
    await guard(startDemo);
  }
}

document.getElementById("connect-form").addEventListener("submit", (event) => {
  event.preventDefault();
  guard(connectChosen);
});
document.getElementById("read-button").addEventListener("click", () => guard(diagnose));
document.getElementById("demo-button").addEventListener("click", () => guard(startDemo));
document.getElementById("disconnect-button").addEventListener("click", () => guard(disconnect));
document.getElementById("scan-button").addEventListener("click", () => guard(scan));
document.getElementById("live-button").addEventListener("click", () => guard(toggleLive));
document.getElementById("raw-form").addEventListener("submit", (event) => guard(() => sendRaw(event)));
document.getElementById("clear-cancel").addEventListener("click", () => document.getElementById("clear-dialog").close());
document.getElementById("clear-go").addEventListener("click", () => guard(confirmClear));

boot();
