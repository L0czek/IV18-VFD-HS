/** Browser controls for the board, over its JSON API or Bluetooth. */

// The board serves this page over plain HTTP, where browsers offer no Bluetooth. A secure page
// comes from another server and can reach the board only over Bluetooth.
const ble = window.isSecureContext ? await import("./ble.js") : undefined;

const el = (id) => document.getElementById(id);
const setText = (id, text) => {
  el(id).textContent = text;
};
const pins = {
  2: ".",
  3: "D",
  4: "C",
  5: "E",
  9: "G",
  10: "B",
  11: "F",
  12: "A",
  14: "D9",
  15: "D1",
  16: "D3",
  17: "D5",
  18: "D8",
  19: "D6",
  20: "D7",
  21: "D4",
  22: "D2",
};
const units = new Map([
  ["temperature_c", "°C"],
  ["humidity_pct", "%"],
  ["pressure_hpa", "hPa"],
  ["ts_pct", "%"],
  ["gas_ohms", "Ω"],
  ["battery_v", "V"],
  ["system_v", "V"],
  ["charger_input_v", "V"],
  ["charge_ma", "mA"],
  ["ico_limit_ma", "mA"],
  ["accel_g", "g"],
  ["gyro_dps", "°/s"],
]);
let noticeTimer;
let statusRequest;
let chargerConfig;
let clock;

function renderTube(display) {
  const energized = display.boost && display.filament && display.brightness > 0;
  el("tube").classList.toggle("live", energized);
  for (const [index, cell] of Object.entries(display.cells)) {
    const digit = el("tube").children[Number(index)];
    for (const segment of digit.children) {
      segment.classList.toggle(
        "lit",
        display.grids[index] && cell.includes(segment.dataset.segment),
      );
    }
  }
  el("tube").setAttribute("aria-label", "Segments D9 to D1: " + display.cells.join(" / "));
  setText("tube-caption", (energized ? "Output active" : "Output off") + " · buffer shown");
  for (const button of el("shows").querySelectorAll("[data-animation]")) {
    button.setAttribute("aria-pressed", String(button.dataset.animation === display.animation));
  }
  setText("display-fault", display.fault || "");
  el("display-fault").hidden = !display.fault;
}

function formatOffset(minutes) {
  const size = Math.abs(minutes);
  const rest = size % 60 ? ":" + String(size % 60).padStart(2, "0") : "";
  return "UTC" + (minutes < 0 ? "−" : "+") + Math.floor(size / 60) + rest;
}

function renderClock(state) {
  // Fill the forms once. Later updates must not overwrite what is being typed.
  if (!clock) {
    el("zone-form").elements.offset.value = state.utc_offset_min;
    el("zone-form").elements.dst.checked = state.eu_dst;
    el("ntp-form").elements.ssid.value = state.wifi_ssid;
    el("ntp-form").elements.server.value = state.ntp_server;
  }
  clock = state;
  setText("clock-local", state.local ?? "—");
  const source = { manual: "set by hand", ntp: "set by NTP" }[state.source];
  setText(
    "clock-state",
    (source ? source + " " + state.age_s + " s ago" : "Time not set") +
      " · " +
      formatOffset(state.current_offset_min),
  );
  setText("ntp-state", state.ntp ? state.network : "Off, the time is set by hand");
  el("ntp-sync").disabled = !state.wifi_ssid;
  el("ntp-forget").disabled = !state.wifi_ssid;
  for (const button of el("faces").querySelectorAll("[data-face]")) {
    button.setAttribute("aria-pressed", String(button.dataset.face === state.face));
  }
}

/** This device's standard offset, and whether it follows European summer time. */
function deviceZone() {
  const offset = (time) => -new Date(time).getTimezoneOffset();
  const year = new Date().getUTCFullYear();
  const change = new Date(Date.UTC(year, 2, 31, 1));
  change.setUTCDate(31 - change.getUTCDay());
  const standard = offset(Date.UTC(year, 0, 1));
  const summer =
    offset(change.getTime() - 1) === standard && offset(change.getTime()) === standard + 60;
  return summer ? [standard, true] : [offset(Date.now()), false];
}

async function useDeviceTime() {
  const zone = deviceZone();
  await action("set_time_zone", zone);
  await action("set_time", [Date.now()]);
  el("zone-form").elements.offset.value = zone[0];
  el("zone-form").elements.dst.checked = zone[1];
}

function renderReadouts(devices) {
  const cards = [];
  for (const [name, values] of Object.entries(devices)) {
    const card = document.createElement("article");
    card.className = "device";
    const title = document.createElement("h3");
    title.textContent = name;
    card.append(title);
    if (values.status && Object.keys(values).length === 1) {
      const status = document.createElement("p");
      status.textContent = values.status;
      card.append(status);
    } else {
      const list = document.createElement("dl");
      for (const [key, value] of Object.entries(values)) {
        const label = document.createElement("dt");
        label.textContent = key.replaceAll("_", " ");
        const reading = document.createElement("dd");
        reading.textContent = formatReading(key, value);
        list.append(label, reading);
      }
      card.append(list);
    }
    cards.push(card);
  }
  el("readouts").replaceChildren(...cards);
}

function formatReading(key, value) {
  const unit = units.get(key);
  if (Array.isArray(value)) {
    return value.map((axis) => axis.toFixed(3)).join(" / ") + " " + unit;
  }
  if (value !== null && typeof value === "object") {
    const fields = Object.entries(value).filter(([, state]) => key !== "contacts" || state);
    return (
      fields.map(([name, state]) => (key === "contacts" ? name : name + " " + state)).join(" · ") ||
      "Released"
    );
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number" && unit) {
    return value.toLocaleString(undefined, { maximumFractionDigits: 2 }) + " " + unit;
  }
  return value ?? "—";
}

/** Shows the battery, which is missing without a measurement and from older firmware. */
function renderBattery(battery) {
  el("battery").hidden = !battery;
  setText("battery-voltage", battery ? battery.voltage_v.toFixed(2) + " V" : "—");
  setText("battery-details", "No reading");
  if (!battery) return;
  const { percent, state } = battery;
  setText("battery-details", "~" + percent + " % · " + state);
  setText("battery-percent", percent + " %");
  el("battery-level").style.width = percent + "%";
  el("battery").classList.toggle("charging", state === "charging");
  el("battery").classList.toggle("low", percent <= 15 && state !== "charging");
  const label = `Battery ${el("battery-voltage").textContent}, about ${percent} %, ${state}`;
  el("battery").setAttribute("aria-label", label);
  el("battery").title = label;
}

function renderStatus(data) {
  renderTube(data.display);
  renderClock(data.clock);
  renderBattery(data.battery);
  const code = data.devices.Bluetooth.pairing_code;
  setText("pairing-code", code ?? "");
  el("pairing").hidden = !code;
  renderReadouts(data.devices);
  setText("vbus", data.analog.vbus_v.toFixed(2) + " V");
  setText("vpp", data.analog.vpp_v.toFixed(2) + " V");
  setText("mq6", data.analog.mq6_adc_v === null ? "—" : data.analog.mq6_adc_v.toFixed(3) + " V");
  const estimate = data.analog.mq6_ohms_est;
  const raw = data.analog.mq6_raw;
  let mq6Details = "GPIO0 / ADC1_CH0";
  if (raw !== undefined) mq6Details += " · raw " + raw;
  if (estimate !== undefined) mq6Details += " · ~" + Math.round(estimate) + " Ω";
  setText("mq6-details", mq6Details);
  setText("addresses", data.scan_error || "I²C · " + (data.addresses.join("  ") || "No responses"));
  const irq = Object.keys(data.irq).filter((name) => data.irq[name]);
  setText("interrupts", "IRQ asserted · " + (irq.join(", ") || "—"));
  el("boost").setAttribute("aria-pressed", String(data.display.boost));
  el("filament").setAttribute("aria-pressed", String(data.display.filament));
  el("heater").setAttribute("aria-pressed", String(data.mq6_heater));
}

async function request(path, options) {
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(4000) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Board returned HTTP " + response.status);
  return result;
}

async function update() {
  if (ble) {
    // `renderLink` shows the state of the connection.
    if (ble.connected()) renderStatus(JSON.parse(await ble.send("status")));
    return;
  }
  try {
    renderStatus(await request("/api/status"));
    setText("connection", "Connected");
    el("connection-light").classList.add("live");
  } catch {
    setText("connection", "Board offline");
    el("connection-light").classList.remove("live");
    renderBattery();
  }
}

async function refresh() {
  statusRequest ??= update()
    .catch((error) => console.warn("No status:", error))
    .finally(() => {
      statusRequest = undefined;
    });
  await statusRequest;
}

function notify(message, error = false) {
  setText("notice", message);
  el("notice").hidden = false;
  el("notice").classList.toggle("error", error);
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => {
    el("notice").hidden = true;
  }, 4000);
}

async function run(name, args) {
  if (ble) return ble.action(name, args);
  const { result } = await request("/api/action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: name, args }),
  });
  return result;
}

async function action(name, args) {
  const result = await run(name, args);
  await statusRequest;
  await refresh();
  return result;
}

/** Shows the state of the Bluetooth connection. */
function renderLink(state, error) {
  const online = state === "connected";
  const titles = {
    offline: "Not connected",
    connecting: "Connecting",
    pairing: "Waiting for the code",
    connected: "Connected",
  };
  setText("connection", titles[state]);
  el("connection-light").classList.toggle("live", online);
  el("link").hidden = online;
  el("link-start").hidden = state === "pairing";
  el("link-pairing").hidden = state !== "pairing";
  el("connect").disabled = !ble.supported || state !== "offline";
  el("disconnect").hidden = state === "offline";
  for (const section of document.querySelectorAll("main > section:not(#link)")) {
    section.inert = !online;
  }
  // This stays, because nobody may be looking when another device takes over.
  setText("link-error", error || "");
  el("link-error").hidden = !error;
  if (online) refresh();
  else renderBattery();
}

function startBluetooth() {
  for (const part of document.querySelectorAll("[data-bluetooth]")) part.hidden = false;
  el("unsupported").hidden = ble.supported;
  ble.onChange(renderLink);
  renderLink("offline");
  el("connect").addEventListener("click", async () => {
    try {
      await ble.connect();
    } catch (error) {
      // Closing the browser's list of devices is not a failure.
      if (error.name !== "NotFoundError") notify(error.message, true);
    }
  });
  el("disconnect").addEventListener("click", () => ble.disconnect());
  bindForm("command-form", (data) => ble.send(data.get("command")), "command-result");
}

function number(value) {
  if (value === "" || !Number.isInteger(Number(value))) {
    throw new Error("Enter an integer or hex value such as 0x6A");
  }
  return Number(value);
}

function hexResult(result) {
  return typeof result === "string" && result
    ? result.match(/.{2}/g).join(" ").toUpperCase()
    : "No bytes returned";
}

function bindForm(id, handler, output) {
  el(id).addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    if (button) button.disabled = true;
    try {
      const result = await handler(new FormData(event.currentTarget), button?.value);
      if (output) setText(output, result);
      notify("Command sent");
    } catch (error) {
      notify(error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  });
}

function bindButton(id, handler) {
  const button = typeof id === "string" ? el(id) : id;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await handler(button);
      notify("Command sent");
    } catch (error) {
      notify(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
}

async function updateChargerConfig(data, operation) {
  el("charger-fields").disabled = true;
  el("charger-read").disabled = true;
  el("charger-apply").disabled = true;
  try {
    if (operation === "apply") {
      const changes = {};
      for (const [name, value] of data.entries()) {
        let setting = value === "" ? null : Number(value);
        if (typeof chargerConfig[name] === "boolean") setting = value === "true";
        if (chargerConfig[name] !== setting) changes[name] = setting;
      }
      chargerConfig = await action("set_charger_config", [changes]);
    } else {
      chargerConfig = await action("get_charger_config", []);
    }
    for (const field of el("charger-fields").elements) {
      field.value = chargerConfig[field.name] ?? "";
    }
    return "Voltage threshold at readback · " + chargerConfig.vindpm_threshold_mv + " mV";
  } finally {
    el("charger-read").disabled = false;
    el("charger-fields").disabled = !chargerConfig;
    el("charger-apply").disabled = !chargerConfig;
  }
}

for (const [index] of Array.from({ length: 9 }).entries()) {
  const digit = document.createElement("div");
  digit.className = "digit";
  for (const name of index === 0 ? "G." : "ABCDEFG.") {
    const seg = document.createElement("span");
    seg.className = "seg " + (name === "." ? "dot" : name.toLowerCase());
    seg.dataset.segment = name;
    digit.append(seg);
  }
  el("tube").append(digit);
}
for (const [pin, name] of Object.entries(pins)) {
  el("pin-options").add(new Option(pin + " · " + name, pin));
}
el("brightness").addEventListener("input", (event) => {
  setText("brightness-value", event.target.value + "%");
});

bindForm("text-form", (data) => action("show", [data.get("text")]));
bindForm("brightness-form", (data) => action("brightness", [number(data.get("brightness"))]));
for (const button of el("faces").querySelectorAll("[data-face]")) {
  bindButton(button, async () => {
    // Without NTP, the clock can only come from here.
    if (clock?.source === "unset" && !(clock.ntp && clock.wifi_ssid)) await useDeviceTime();
    await action("clock", [button.dataset.face]);
  });
}
for (const button of el("shows").querySelectorAll("[data-animation]")) {
  bindButton(button, () => action("animate", [button.dataset.animation]));
}
bindButton("animation-off", () => action("animate", [false]));
bindButton("clock-off", () => action("clock", [false]));
bindButton("device-time", useDeviceTime);
bindForm("time-form", (data) => action("set_time", [data.get("time")]));
bindForm("zone-form", (data) =>
  action("set_time_zone", [number(data.get("offset")), data.get("dst") !== null]),
);
bindForm("ntp-form", async (data) => {
  // Set the server first, because joining restarts the access point.
  await action("set_ntp_server", [data.get("server").trim()]);
  await action("set_wifi", [data.get("ssid"), data.get("password")]);
});
bindButton("ntp-sync", () => action("sync_ntp", []));
bindButton("ntp-forget", () => action("set_wifi", ["", ""]));
bindForm("charger-form", updateChargerConfig, "charger-result");
bindForm("pattern-form", (data) =>
  action("pattern", [number(data.get("grid")), data.get("segments").toUpperCase()]),
);
bindForm("pin-form", (data, op) =>
  action("pin", [number(data.get("pin")), op === "on", number(data.get("grid"))]),
);
bindForm(
  "i2c-form",
  async (data, op = "read_regs") => {
    const addr = number(data.get("address"));
    const count = number(data.get("count"));
    const bytes = data.get("bytes");
    if (op === "transfer") return hexResult(await action(op, [addr, bytes, count]));
    const reg = number(data.get("register"));
    if (op === "write_regs") return (await action(op, [addr, reg, bytes])) + " bytes written";
    return hexResult(await action(op, [addr, reg, count]));
  },
  "i2c-result",
);
bindForm(
  "uart-form",
  async (data) =>
    hexResult(
      await action("uart", [
        number(data.get("port")),
        number(data.get("baud")),
        data.get("bytes"),
        number(data.get("count")),
      ]),
    ),
  "uart-result",
);
bindForm("wiper-form", (data) => action("wiper", [number(data.get("wiper"))]));
bindForm("led-form", (data) => {
  const rgb = data
    .get("color")
    .slice(1)
    .match(/.{2}/g)
    .map((part) => Number.parseInt(part, 16));
  return action("led", [number(data.get("pixel")), rgb]);
});
bindButton("leds-off", () => action("led", [-1, [0, 0, 0]]));
for (const [id, name] of [
  ["boost", "boost"],
  ["filament", "filament"],
  ["heater", "mq6_heat"],
]) {
  bindButton(id, (button) => action(name, [button.getAttribute("aria-pressed") !== "true"]));
}
for (const [id, name] of [
  ["stop", "stop"],
  ["scan", "scan"],
  ["sample", "sample_charger"],
  ["start-display", "start_display"],
]) {
  bindButton(id, () => action(name, []));
}

if (ble) startBluetooth();
refresh();
setInterval(refresh, 900);
