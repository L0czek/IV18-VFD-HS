"""Serve the bench dashboard and its small JSON API on the board's access point."""

import asyncio
import json
from binascii import hexlify
from os import urandom
from time import ticks_diff, ticks_ms  # ty: ignore[unresolved-import]  # MicroPython.

import network  # ty: ignore[unresolved-import]  # MicroPython.

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_HEADER = 2048
MAX_BODY = 768


def _actions(board):
    return {
        "show": board.tube.show,
        "pattern": board.tube.pattern,
        "electrode": board.tube.set_electrode,
        "pin": board.tube.set_pin,
        "brightness": board.tube.set_brightness,
        "boost": board.display_power,
        "filament": board.tube.heat,
        "start_display": board.start_display,
        "stop": board.stop,
        "scan": board.scan,
        "read_regs": board.read_regs,
        "write_regs": board.write_regs,
        "transfer": board.transfer,
        "wiper": board.set_wiper,
        "sample_charger": board.sample_charger,
        "get_charger_config": board.get_charger_config,
        "set_charger_config": board.set_charger_config,
        "led": board.set_led,
        "mq6_heat": board.mq6_heat,
        "uart": board.uart,
    }


async def _request(stream):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = await stream.read(512)
        if not chunk:
            raise EOFError
        data += chunk
        if len(data) > MAX_HEADER:
            raise ValueError("Request headers are too large")
    head, body = data.split(b"\r\n\r\n", 1)
    headers = head.decode("ascii").split("\r\n")
    first = headers.pop(0)
    method, path, _version = first.split(" ")
    if method != "POST":
        return method, path, b""
    fields = dict(line.lower().split(":", 1) for line in headers if ":" in line)
    if fields.get("content-type", "").strip() != "application/json":
        raise ValueError("POST requires application/json")
    length = int(fields.get("content-length", "0"))
    if not 0 < length <= MAX_BODY or len(body) > length:
        raise ValueError("Invalid request body size")
    return method, path, body + await stream.readexactly(length - len(body))


def _header(stream, status, content_type):
    stream.write(
        (
            f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
    )


async def _json(stream, value, status="200 OK"):
    _header(stream, status, "application/json")
    stream.write(json.dumps(value).encode())
    await stream.drain()


async def _asset(stream, asset):
    filename, content_type = asset
    with open(filename, "rb") as file:
        _header(stream, "200 OK", content_type)
        while chunk := file.read(1024):
            stream.write(chunk)
            await stream.drain()


def _invoke(actions, body):
    command = json.loads(body)
    if not isinstance(command, dict):
        raise ValueError("Send an action object")
    name = command.get("action")
    arguments = command.get("args", [])
    if (
        not isinstance(name, str)
        or name not in actions
        or not isinstance(arguments, list)
    ):
        raise ValueError("Unknown action or invalid arguments")
    trace = name in ("boost", "filament", "start_display")
    if trace:
        print(f"[display] action {name} {arguments} begin")
    result = actions[name](*arguments)
    if trace:
        print(f"[display] action {name} complete")
    return hexlify(result).decode() if isinstance(result, bytes) else result


async def _route(stream, board, actions, request):
    method, path, body = request
    if method == "GET" and path in ASSETS:
        await _asset(stream, ASSETS[path])
    elif method == "GET" and path == "/api/status":
        await _json(stream, board.status())
    elif method == "POST" and path == "/api/action":
        await _json(stream, {"result": _invoke(actions, body)})
    else:
        await _json(stream, {"error": "Route not found"}, "404 Not Found")


async def _connection(reader, writer, board, actions):
    try:
        wait_for_ms = asyncio.wait_for_ms  # ty: ignore[unresolved-attribute]  # MicroPython.
        request = await wait_for_ms(_request(reader), 2000)
        await wait_for_ms(_route(writer, board, actions, request), 3000)
    except (ValueError, TypeError, OSError) as exc:
        try:
            await wait_for_ms(
                _json(writer, {"error": str(exc)}, "400 Bad Request"), 500
            )
        except (OSError, asyncio.TimeoutError):
            return
    except (EOFError, asyncio.TimeoutError):
        return
    finally:
        writer.close()
        await writer.wait_closed()


async def _run(board, address):
    actions = _actions(board)

    async def client(reader, writer):
        await _connection(reader, writer, board, actions)

    sleep_ms = asyncio.sleep_ms  # ty: ignore[unresolved-attribute]  # MicroPython.
    server = await asyncio.start_server(client, address, 80, backlog=3)
    joystick_tick = ticks_ms()
    previous_display = (False, False)
    try:
        while True:
            display = (board.tube.enabled, board.tube.filament)
            trace = display != previous_display and any(display)
            if trace:
                print(
                    f"[display] boost={display[0]} filament={display[1]} VPP check begin"
                )
            board.monitor_vpp()
            if trace:
                print("[display] refresh begin")
            board.tube.refresh()
            if trace:
                print("[display] refresh complete")
            previous_display = (board.tube.enabled, board.tube.filament)
            now = ticks_ms()
            if ticks_diff(now, joystick_tick) >= 30:
                board.poll_joystick()
                joystick_tick = now
            await sleep_ms(1 if board.tube.enabled else 15)
    finally:
        server.close()
        await server.wait_closed()


def serve(board):
    """Run the access point and dashboard until interrupted from USB."""
    ap = network.WLAN(network.WLAN.IF_AP)
    password = hexlify(urandom(8)).decode()
    try:
        ap.active(True)
        ap.config(ssid="IV18-Bench", security=3, key=password, max_clients=3)
        address = ap.ifconfig()[0]
        print("Join IV18-Bench with password", password)
        print(f"Open http://{address}/  |  Ctrl-C stops the dashboard")
        asyncio.run(_run(board, address))
    finally:
        try:
            board.stop()
        finally:
            ap.active(False)
