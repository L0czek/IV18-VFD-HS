/** Browser controls for the board-local JSON API. */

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
  setText("display-fault", display.fault || "");
  el("display-fault").hidden = !display.fault;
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

function renderStatus(data) {
  renderTube(data.display);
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
  try {
    renderStatus(await request("/api/status"));
    setText("connection", "Connected");
    el("connection-light").classList.add("live");
  } catch {
    setText("connection", "Board offline");
    el("connection-light").classList.remove("live");
  }
}

async function refresh() {
  statusRequest ??= update().finally(() => {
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

async function action(name, args) {
  const result = await request("/api/action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: name, args }),
  });
  await statusRequest;
  await refresh();
  return result.result;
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
  const button = el(id);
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

refresh();
setInterval(refresh, 900);
