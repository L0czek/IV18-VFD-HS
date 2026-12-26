/** The board's console commands over the Nordic UART Service. */

const SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e";
const COMMANDS = "6e400002-b5a3-f393-e0a9-e50e24dcca9e";
const REPLIES = "6e400003-b5a3-f393-e0a9-e50e24dcca9e";
/** Fits the smallest packet. Browsers do not tell which size the connection allows. */
const PACKET = 20;
const MAX_LINE = 512;
const REPLY_TIME = 15_000;
/** The board disconnects a device that has not paired after this time. */
const PAIRING_TIME = 60_000;
const RECONNECTS = 5;
/** The board's last line for a device that has to make room for another one. */
const TAKEN_OVER = "Error: Another device took over the board";
/** The board does not accept a replaced device again before this time. */
const TAKEOVER_PAUSE = 10_000;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let report = () => {};
let device;
/** The characteristic for commands while the board is ready to take them. */
let commands;
/** Set while someone sets up the connection, and so also handles its failure. */
let opening = false;
let pending;
/** When another device took over. */
let replaced = -Infinity;
let received = "";
let decoder;
let queue = Promise.resolve();

export const supported = "bluetooth" in navigator;
export const connected = () => commands !== undefined;

/** Calls `listener` with "offline", "connecting", "pairing" or "connected" and maybe an error. */
export function onChange(listener) {
  report = listener;
}

/** Lets the user choose a board and connects to it. Call this from a click. */
export async function connect() {
  // Ends a connection that is still being restored.
  if (device) disconnect();
  const chosen = await navigator.bluetooth.requestDevice({ filters: [{ services: [SERVICE] }] });
  device = chosen;
  device.addEventListener("gattserverdisconnected", lost);
  opening = true;
  try {
    const pause = replaced + TAKEOVER_PAUSE - Date.now();
    if (pause > 0) {
      report("connecting");
      await sleep(pause);
      if (device !== chosen) return;
    }
    await open(chosen);
  } catch (error) {
    disconnect();
    throw error;
  } finally {
    opening = false;
  }
}

export function disconnect(error) {
  const old = device;
  // Without a current device, `lost` stops reconnecting.
  device = undefined;
  old?.removeEventListener("gattserverdisconnected", lost);
  close(error ?? "Disconnected");
  old?.gatt.disconnect();
  report("offline", error);
}

/** Runs a dashboard action and returns its result. */
export async function action(name, args) {
  // The text of `show` is taken literally, without JSON escapes.
  const words = name === "show" ? [`"${args[0]}"`] : args.map((arg) => JSON.stringify(arg));
  const reply = await send([name, ...words].join(" "));
  return reply === "OK" ? null : JSON.parse(reply);
}

/** Sends one command line and returns the reply. Lines are sent one after another. */
export function send(line) {
  const reply = queue.then(() => exchange(line));
  queue = reply.catch(() => {});
  return reply;
}

async function open(target) {
  report("connecting");
  const server = await target.gatt.connect();
  const service = await server.getPrimaryService(SERVICE);
  const output = await service.getCharacteristic(COMMANDS);
  const replies = await service.getCharacteristic(REPLIES);
  received = "";
  decoder = new TextDecoder();
  replies.addEventListener("characteristicvaluechanged", receive);
  await pair(target, replies);
  // The first line ending tells the board not to take a pause for the end of a command.
  await output.writeValueWithResponse(new Uint8Array([10]));
  commands = output;
  report("connected");
}

/** Subscribes to the replies. The board refuses that until the browser's device has paired. */
async function pair(target, replies) {
  const deadline = Date.now() + PAIRING_TIME;
  // A device that knows the board needs no code and is ready before this.
  const hint = setTimeout(() => report("pairing"), 1500);
  try {
    for (;;) {
      try {
        await replies.startNotifications();
        return;
      } catch (error) {
        if (!target.gatt.connected) {
          throw new Error("Pairing did not finish. Try again, and check the code.", {
            cause: error,
          });
        }
        if (Date.now() > deadline) throw error;
        await sleep(1000);
      }
    }
  } finally {
    clearTimeout(hint);
  }
}

function receive(event) {
  received += decoder.decode(event.target.value, { stream: true });
  // Only the end of a reply has a carriage return.
  if (!received.endsWith("\r\n")) return;
  const reply = received.slice(0, -2);
  received = "";
  if (reply === TAKEN_OVER) {
    // Reconnecting by itself, the page would fight with the other device.
    replaced = Date.now();
    disconnect("Another device took over the board");
    return;
  }
  pending?.resolve(reply);
}

async function exchange(line) {
  if (!commands) throw new Error("Connect to the board first");
  const bytes = new TextEncoder().encode(line.trim() + "\n");
  if (bytes.length === 1) throw new Error("Enter a command");
  if (bytes.length > MAX_LINE) throw new Error("The command is too long");
  const output = commands;
  const reply = new Promise((resolve, reject) => {
    pending = { resolve, reject };
  });
  // A failed write reports its own error.
  reply.catch(() => {});
  const timer = setTimeout(() => close("The board did not answer"), REPLY_TIME);
  let text;
  try {
    for (let start = 0; start < bytes.length; start += PACKET) {
      await output.writeValueWithResponse(bytes.slice(start, start + PACKET));
    }
    text = await reply;
  } catch (error) {
    // The board may hold half a command, or send this reply later. Start afresh.
    if (output === commands) close(error.message);
    if (device?.gatt.connected) device.gatt.disconnect();
    throw error;
  } finally {
    clearTimeout(timer);
    pending = undefined;
  }
  if (text.startsWith("Error: ")) throw new Error(text.slice(7));
  return text;
}

function close(reason) {
  commands = undefined;
  pending?.reject(new Error(reason));
}

async function lost(event) {
  const target = event.target;
  // The event can be late, when the next connection already exists.
  if (opening || device !== target || target.gatt.connected) return;
  close("The connection was lost");
  opening = true;
  try {
    for (let attempt = 1; attempt <= RECONNECTS; attempt += 1) {
      report("connecting");
      await sleep(attempt * 500);
      if (device !== target) return;
      try {
        await open(target);
        return;
      } catch {
        if (device !== target) return;
        target.gatt.disconnect();
      }
    }
    disconnect("The connection was lost");
  } finally {
    opening = false;
  }
}
