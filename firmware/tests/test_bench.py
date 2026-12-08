"""Host tests for the MicroPython bench with simulated peripheral boundaries."""

import asyncio
import importlib
import json
import sys
import time
import unittest
from pathlib import Path
from struct import pack_into
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

DEVICE = Path(__file__).resolve().parents[1] / "device"
sys.path.insert(0, str(DEVICE))


class Pin:
    IN, OUT = range(2)

    def __init__(self, number, mode=None, *, value=0):
        self.number = number
        self.level = value

    def __call__(self, value=None):
        if value is not None:
            self.level = value
        return self.level


class PWM:
    registers = {
        0x60007050: 1,  # Both channels use timer 1.
        0x60007028: 1,
        0x600070A8: 11,
    }

    def __init__(self, pin, *, freq, duty_u16):
        self.freq = freq
        selector, self.channel = {7: (0x60091570, 4), 15: (0x60091590, 2)}[pin.number]
        self.registers[selector] = self.channel
        self.registers[0x60007004 + 20 * self.channel] = 0
        self.duty = duty_u16
        self.phase = 0

    def duty_u16(self, duty):
        self.duty = duty
        self.phase = self.registers.get(0x60007004 + 20 * self.channel, 0)

    def deinit(self):
        self.duty = 0


class ADC:
    ATTN_0DB = 0
    ATTN_11DB = 3

    def __init__(self, pin, *, atten):
        self.uv = {0: 1_100_000, 2: 877_000, 3: 625_000}[pin.number]

    def read_uv(self):
        return self.uv

    def read_u16(self):
        return 20_000


class SPI:
    def __init__(self, **pins):
        self.words = []

    def write(self, data):
        self.words.append(int.from_bytes(data, "big"))


class Bus:
    def __init__(self, index, **options):
        self.regs = {
            (0x6A, 0x00): b"\x48",
            (0x6A, 0x01): b"\x85",
            (0x6A, 0x02): b"\x1d",
            (0x6A, 0x07): b"\x9d",
            (0x6A, 0x0B): b"\x74",
            (0x6A, 0x0C): b"\x00",
            (0x6A, 0x0D): b"\x12",
            (0x6A, 0x0E): b"\x55\x56\x20\x98\x03",
            (0x6A, 0x13): b"\xc8",
            (0x6A, 0x14): b"\x19",
        }
        self.calls = []
        self.joystick = 255
        self.ack = None

    def scan(self):
        return [0x27, 0x6A]

    def readfrom_mem(self, address, register, count):
        self.calls.append(("register", address, register, count))
        return self.regs[address, register][:count]

    def writeto_mem(self, address, register, payload):
        self.calls.append(("register write", address, register, payload))
        self.regs[address, register] = bytes(payload)

    def writeto(self, address, payload, stop):
        self.calls.append(("write", address, payload, stop))
        return len(payload) if self.ack is None else self.ack

    def readfrom(self, address, count):
        self.calls.append(("read", address, count))
        return bytes((self.joystick,)) * count


def load_device():
    hardware = ModuleType("machine")
    for name, value in {
        "Pin": Pin,
        "PWM": PWM,
        "SoftSPI": SPI,
        "ADC": ADC,
        "I2C": Bus,
        "UART": object,
        "mem32": PWM.registers,
    }.items():
        setattr(hardware, name, value)
    pixels = ModuleType("neopixel")
    vars(pixels)["NeoPixel"] = object
    network = ModuleType("network")
    modules = {"machine": hardware, "neopixel": pixels, "network": network}
    with (
        patch.dict(sys.modules, modules),
        patch.multiple(
            time,
            create=True,
            ticks_ms=lambda: int(time.monotonic() * 1000),
            ticks_diff=lambda a, b: a - b,
            sleep_ms=lambda _ms: None,
            sleep_us=lambda _us: None,
        ),
    ):
        return tuple(
            importlib.import_module(name)
            for name in ("board", "dashboard", "iv18", "bme680", "peripherals")
        )


board, dashboard, iv18, bme680, peripherals = load_device()


def make_board(imu_address=None, *, mq6=False):
    return board.Board(
        SimpleNamespace(
            IMU_ADDRESS=imu_address,
            PD_FITTED=False,
            MQ6_FITTED=mq6,
            MQ6_LOAD_OHMS=10_000 if mq6 else None,
            LED_COUNT=0,
        )
    )


class TubeTests(unittest.TestCase):
    def test_text_packs_grid_and_segment_bits(self):
        tube = iv18.Tube()
        tube.show("-12345678.")
        tube.power(True)
        tube.heat(True)
        tube.refresh()
        self.assertEqual(len(tube.spi.words), 9)
        self.assertEqual(tube.spi.words[0], (1 << 8) | (1 << 1))
        self.assertEqual(tube.spi.words[-1], (1 << 16) | 255)
        self.assertEqual(tube.blank(), 1)

    def test_filament_keeps_running_without_display_refresh(self):
        tube = iv18.Tube()
        with patch.object(iv18, "PWM", side_effect=PWM) as start_pwm:
            tube.heat(True)
            tube.heat(True)
            self.assertEqual(start_pwm.call_count, 2)
        first, second = tube._filament_pwm
        self.assertEqual((first.freq, second.freq), (20_000, 20_000))
        self.assertEqual((first.duty, second.duty), (31_457, 31_457))
        self.assertEqual((first.phase, second.phase), (0, 1024))

        with patch.object(tube, "_slot") as slot:
            tube.refresh()
            slot.assert_not_called()
        tube.power(True)
        tube.refresh()
        self.assertEqual((first.duty, second.duty), (31_457, 31_457))
        tube.heat(False)
        self.assertFalse(tube.filament)
        self.assertEqual((first.duty, second.duty), (0, 0))
        self.assertEqual(
            (PWM.registers[0x60091570], PWM.registers[0x60091590]), (640, 640)
        )

    def test_filament_start_failure_releases_pwm_and_can_retry(self):
        tube = iv18.Tube()
        first = PWM(tube.f1, freq=20_000, duty_u16=0)
        with (
            patch.object(first, "deinit", wraps=first.deinit) as deinit,
            patch.object(
                iv18, "PWM", side_effect=(first, RuntimeError("no PWM channel"))
            ),
            self.assertRaisesRegex(RuntimeError, "no PWM channel"),
        ):
            tube.heat(True)
        deinit.assert_called_once_with()
        self.assertFalse(tube.filament)
        tube.heat(True)
        self.assertTrue(tube.filament)
        tube.stop()

    def test_filament_requires_pwm_channels_on_the_same_timer(self):
        tube = iv18.Tube()
        with (
            patch.dict(PWM.registers, {0x60007028: 2}),
            self.assertRaisesRegex(RuntimeError, "share an LEDC timer"),
        ):
            tube.heat(True)
        self.assertFalse(tube.filament)

    def test_rejects_bad_glyph_and_unconnected_electrode(self):
        tube = iv18.Tube()
        for text in ("123456789", "12@", "１２"):
            with self.assertRaises(ValueError):
                tube.show(text)
        with self.assertRaises(ValueError):
            tube.set_pin(6, True)

    def test_can_assert_grid_only_and_clear_independent_of_segment(self):
        tube = iv18.Tube()
        tube.set_pin(14, True)
        tube.power(True)
        tube.refresh()
        self.assertEqual(tube.spi.words, [1 << 8])
        tube.set_pin(14, False)
        tube.set_pin(12, True, 2)
        tube.refresh()
        self.assertEqual(tube.spi.words[-1], (1 << 15) | (1 << 7))


class BoardTests(unittest.TestCase):
    def test_status_uses_dividers_and_reads_the_joystick(self):
        device = make_board(mq6=True)
        device.i2c.joystick = 251
        result = device.status()
        self.assertAlmostEqual(result["analog"]["vbus_v"], 5.0, places=2)
        self.assertEqual(result["analog"]["vpp_v"], 30.0)
        self.assertAlmostEqual(result["analog"]["mq6_ohms_est"], 20_000)
        self.assertTrue(result["devices"]["Joystick"]["contacts"]["push"])
        self.assertEqual(device.status()["devices"]["Joystick"]["presses"]["push"], 1)
        self.assertEqual(result["devices"]["Environment"]["status"], "No response")

    def test_conflict_blocks_every_raw_route_to_charger_address(self):
        device = make_board(0x6A)
        for action in (
            lambda: device.read_regs(0x6A, 1),
            lambda: device.write_regs(0x6A, 1, "AB"),
            lambda: device.transfer(0x6A, count=1),
            device.sample_charger,
            device.get_charger_config,
            lambda: device.set_charger_config({"input_current_ma": 1000}),
        ):
            with self.assertRaisesRegex(ValueError, "share 0x6A"):
                action()
        self.assertIn("conflict", device.status()["devices"]["Motion"]["status"])
        self.assertFalse(any(call[1] == 0x6A for call in device.i2c.calls))

    def test_repeated_start_and_short_write(self):
        device = make_board()
        self.assertEqual(device.transfer(0x27, "12", 1), b"\xff")
        self.assertEqual(
            device.i2c.calls[-2:], [("write", 0x27, b"\x12", False), ("read", 0x27, 1)]
        )
        device.i2c.ack = 0
        with self.assertRaisesRegex(OSError, "acknowledge"):
            device.transfer(0x27, "12", 1)
        with self.assertRaisesRegex(ValueError, "hexadecimal"):
            device.write_regs(0x6A, 0, "0")

    def test_charger_converts_only_after_adc_sample(self):
        device = make_board()
        self.assertNotIn("battery_v", device.status()["devices"]["Charger"])
        device.sample_charger()
        self.assertEqual(device.read_regs(0x6A, 2), b"\x9d")
        self.assertTrue(device.status()["devices"]["Charger"]["adc_busy"])
        device.i2c.regs[0x6A, 2] = b"\x1d"
        self.assertEqual(device.status()["devices"]["Charger"]["battery_v"], 4.004)

    def test_reads_charger_config_without_writing(self):
        device = make_board()
        self.assertEqual(
            device.get_charger_config(),
            {
                "input_current_ma": 500,
                "ilim_enabled": True,
                "ico_enabled": True,
                "auto_dpdm_enabled": True,
                "vindpm_override_mv": None,
                "vindpm_threshold_mv": 4400,
                "vindpm_offset_mv": 500,
                "watchdog_s": 40,
            },
        )
        self.assertFalse(any(call[0] == "register write" for call in device.i2c.calls))
        charger = device.status()["devices"]["Charger"]
        self.assertEqual(charger["ico_limit_ma"], 500)
        self.assertTrue(charger["voltage_dpm_active"])
        self.assertTrue(charger["current_dpm_active"])

    def test_sets_charger_limits_and_preserves_unrelated_bits(self):
        device = make_board()
        device.i2c.regs[0x6A, 0] = b"\xc8"  # High-impedance mode.
        config = device.set_charger_config(
            {
                "input_current_ma": 3250,
                "ilim_enabled": False,
                "ico_enabled": False,
                "auto_dpdm_enabled": False,
                "vindpm_offset_mv": 3100,
                "vindpm_override_mv": 3900,
                "watchdog_s": 0,
            }
        )
        self.assertEqual(config["input_current_ma"], 3250)
        self.assertFalse(config["ilim_enabled"])
        self.assertFalse(config["ico_enabled"])
        self.assertFalse(config["auto_dpdm_enabled"])
        self.assertEqual(config["watchdog_s"], 0)
        self.assertEqual(config["vindpm_offset_mv"], 3100)
        self.assertEqual(config["vindpm_override_mv"], 3900)
        self.assertEqual(config["vindpm_threshold_mv"], 3900)
        for register, value in ((0, 0xBF), (1, 0x9F), (2, 0x0C), (7, 0x8D), (13, 0x8D)):
            self.assertEqual(device.i2c.regs[0x6A, register], bytes((value,)))

    def test_restores_relative_vindpm_with_a_partial_update(self):
        device = make_board()
        device.set_charger_config({"vindpm_override_mv": 15300})
        device.i2c.calls.clear()
        config = device.set_charger_config({"vindpm_override_mv": None})
        self.assertIsNone(config["vindpm_override_mv"])
        writes = [call for call in device.i2c.calls if call[0] == "register write"]
        self.assertEqual(writes, [("register write", 0x6A, 0x0D, b"\x7f")])

    def test_invalid_charger_config_causes_no_bus_transactions(self):
        device = make_board()
        device.i2c.calls.clear()
        for setting in (
            {"input_current_ma": 499},
            {"input_current_ma": 3300},
            {"input_current_ma": True},
            {"vindpm_override_mv": 3800},
            {"vindpm_override_mv": 15350},
            {"vindpm_offset_mv": -100},
            {"ilim_enabled": 0},
            {"watchdog_s": 20},
            {"unknown": False},
            [],
        ):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                device.set_charger_config(setting)
        self.assertEqual(device.i2c.calls, [])

    def test_charger_config_can_be_retried_after_a_partial_write(self):
        device = make_board()
        write_register = device.i2c.writeto_mem

        def fail_current_write(address, register, payload):
            if register == 0:
                raise OSError("No acknowledgement")
            write_register(address, register, payload)

        settings = {"watchdog_s": 0, "input_current_ma": 1000}
        with (
            patch.object(device.i2c, "writeto_mem", fail_current_write),
            self.assertRaisesRegex(OSError, "register 0x00 write failed"),
        ):
            device.set_charger_config(settings)
        config = device.get_charger_config()
        self.assertEqual(config["watchdog_s"], 0)
        self.assertEqual(config["input_current_ma"], 500)
        self.assertEqual(device.set_charger_config(settings)["input_current_ma"], 1000)

    def test_overvoltage_shuts_down_boost_and_filament(self):
        device = make_board()
        device.start_display()
        first, second = device.tube._filament_pwm
        device.adcs["vpp"].uv = 800_000
        with patch("builtins.print") as serial:
            device.monitor_vpp()
        display = device.status()["display"]
        self.assertEqual((device.tube.hv(), device.tube.blank()), (1, 1))
        self.assertFalse(display["boost"])
        self.assertFalse(display["filament"])
        self.assertEqual((first.duty, second.duty), (0, 0))
        self.assertIn("38.4 V", display["fault"])
        serial.assert_called_once_with(
            "[display] VPP shutdown: VPP reached 38.4 V (35 V limit)"
        )


class SensorTests(unittest.TestCase):
    def test_environment_compensates_a_valid_forced_measurement(self):
        coeffs = bytearray(42)
        pack_into("<hb", coeffs, 0, 26_000, 3)
        pack_into("<Hh", coeffs, 4, 37_000, -10_000)
        pack_into("<H", coeffs, 31, 26_000)
        coeffs[23:26] = bytes((56, 68, 31))
        field = bytearray(17)
        field[0] = 0x80
        field[2:5] = (450_000 << 4).to_bytes(3, "big")
        field[5:8] = (500_000 << 4).to_bytes(3, "big")
        field[8:10] = (30_000).to_bytes(2, "big")
        field[13:15] = bytes((128, 0x38))
        registers = {
            0xD0: b"\x61",
            0xF0: b"\x00",
            0x8A: coeffs[:23],
            0xE1: coeffs[23:37],
            0x00: coeffs[37:],
            0x1D: field,
        }
        writes = []
        sensor = bme680.Environment(
            lambda addr, count: registers[addr][:count],
            lambda addr, value: writes.append((addr, value)),
        )
        result = sensor.read_ready()
        self.assertAlmostEqual(result["temperature_c"], 26.04, places=1)
        self.assertGreater(result["pressure_hpa"], 980)
        self.assertLess(result["pressure_hpa"], 1030)
        self.assertAlmostEqual(result["humidity_pct"], 75.53, places=1)
        self.assertTrue(result["gas_heater_stable"])
        self.assertAlmostEqual(result["gas_ohms"], 31281.28, places=1)
        self.assertEqual(writes[-1], (0x74, b"\x49"))

    def test_pd_only_reads_application_registers_in_app_mode(self):
        calls = []

        def read(register, count):
            calls.append(register)
            return b"\x04PTCH"

        self.assertEqual(peripherals.pd_status(read), {"mode": "PTCH"})
        self.assertEqual(calls, [3])


class DashboardStartupTests(unittest.TestCase):
    def test_enables_access_point_before_configuring_it(self):
        device = make_board()
        ap = Mock()
        ap.ifconfig.return_value = ("192.168.4.1",)
        wlan = Mock(IF_AP=1, return_value=ap)

        def configure(**_settings):
            ap.active.assert_called_once_with(True)

        async def run(served_board, address):
            self.assertIs(served_board, device)
            self.assertEqual(address, "192.168.4.1")
            ap.config.assert_called_once()

        ap.config.side_effect = configure
        with (
            patch.object(dashboard.network, "WLAN", wlan, create=True),
            patch.object(dashboard, "_run", run),
            patch("builtins.print"),
        ):
            dashboard.serve(device)

        self.assertEqual(ap.active.call_args_list, [call(True), call(False)])


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_scans_display_without_a_client(self):
        device = make_board()
        device.tube.show("1")
        device.start_display()
        server = Mock(wait_closed=AsyncMock())
        with (
            patch.object(dashboard.asyncio, "start_server", return_value=server),
            patch.object(
                dashboard.asyncio,
                "sleep_ms",
                AsyncMock(side_effect=(None, asyncio.CancelledError())),
                create=True,
            ),
            patch("builtins.print"),
            self.assertRaises(asyncio.CancelledError),
        ):
            await dashboard._run(device, "192.168.4.1")
        self.assertEqual(device.tube.spi.words, [0x10060, 0x10060])
        server.close.assert_called_once_with()
        device.stop()

    def test_display_request_logs_around_the_gpio_command(self):
        device = make_board()
        with patch("builtins.print") as serial:
            dashboard._invoke(
                dashboard._actions(device), b'{"action":"boost","args":[true]}'
            )
        self.assertEqual(device.tube.hv(), 0)
        self.assertEqual(
            serial.call_args_list,
            [
                call("[display] action boost [True] begin"),
                call("[display] action boost complete"),
            ],
        )
        with patch("builtins.print") as serial:
            dashboard._invoke(
                dashboard._actions(device), b'{"action":"filament","args":[true]}'
            )
        self.assertTrue(device.tube.filament)
        first, second = device.tube._filament_pwm
        self.assertEqual((first.duty, second.duty), (31_457, 31_457))
        self.assertEqual(
            serial.call_args_list,
            [
                call("[display] action filament [True] begin"),
                call("[display] action filament complete"),
            ],
        )

    async def test_post_accepts_split_body(self):
        body = b'{"action":"show","args":["12"]}'
        reader = asyncio.StreamReader()
        headers = (
            "POST /api/action HTTP/1.1\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        )
        reader.feed_data(headers.encode() + body[:10])
        reader.feed_data(body[10:])
        self.assertEqual(
            await dashboard._request(reader), ("POST", "/api/action", body)
        )

    async def test_post_rejects_unexpected_content_type(self):
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"POST /api/action HTTP/1.1\r\nContent-Type: text/plain\r\n\r\n"
        )
        with self.assertRaisesRegex(ValueError, "application/json"):
            await dashboard._request(reader)

    def test_raw_reads_are_hex_and_unlisted_actions_are_rejected(self):
        actions = dashboard._actions(make_board())
        payload = json.dumps({"action": "read_regs", "args": [0x6A, 0x0B]}).encode()
        self.assertEqual(dashboard._invoke(actions, payload), "74")
        with self.assertRaisesRegex(ValueError, "Unknown action"):
            dashboard._invoke(actions, b'{"action":"__init__"}')

    def test_charger_config_actions_read_and_apply_settings(self):
        actions = dashboard._actions(make_board())
        initial = dashboard._invoke(actions, b'{"action":"get_charger_config"}')
        self.assertEqual(initial["input_current_ma"], 500)
        result = dashboard._invoke(
            actions,
            b'{"action":"set_charger_config","args":[{"input_current_ma":1000}]}',
        )
        self.assertEqual(result["input_current_ma"], 1000)
