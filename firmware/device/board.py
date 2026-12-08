"""Board controls and measurements shared by the USB REPL and browser."""

from binascii import unhexlify
from time import sleep_ms, ticks_diff, ticks_ms  # ty: ignore[unresolved-import]  # MicroPython.

from machine import ADC, I2C, UART, Pin  # ty: ignore[unresolved-import]  # MicroPython.
from neopixel import NeoPixel  # ty: ignore[unresolved-import]  # MicroPython.

import bench_config
from iv18 import Tube
from peripherals import (
    CHARGER,
    CONTACTS,
    ENVIRONMENT,
    JOYSTICK,
    PD,
    WIPER,
    apply_charger_config,
    charger_config,
    charger_status,
    pd_status,
    sensor,
)


def _integer(value, lower, upper, label):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{label} must be an integer from {lower} to {upper}")
    return value


def _bytes(value):
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str) and len(value) <= 192:
        try:
            data = unhexlify("".join(value.split()))
        except ValueError as exc:
            raise ValueError(
                "Enter complete hexadecimal bytes, for example 01 FF"
            ) from exc
    else:
        raise ValueError("Enter bytes or a hexadecimal string")
    if len(data) > 64:
        raise ValueError("A transfer can contain at most 64 bytes")
    return data


class Board:
    """Bring-up controls for one IV-18 ESP32-C6 assembly."""

    def __init__(self, config=bench_config):
        self.tube = Tube()
        self.mq6_output = Pin(8, Pin.OUT, value=0)
        self.chg_irq = Pin(5, Pin.IN)
        self.joy_irq = Pin(6, Pin.IN)
        self.imu_irq = Pin(1, Pin.IN)
        self.adcs = {
            "vbus": ADC(Pin(2), atten=ADC.ATTN_11DB),
            "vpp": ADC(Pin(3), atten=ADC.ATTN_0DB),
            "mq6": ADC(Pin(0), atten=ADC.ATTN_11DB),
        }
        self.i2c = I2C(0, sda=Pin(10), scl=Pin(11), freq=100_000, timeout=20_000)
        self.config = config
        self._collision = config.IMU_ADDRESS == CHARGER
        if config.IMU_ADDRESS not in (None, CHARGER, 0x6B):
            raise ValueError("IMU_ADDRESS must be None, 0x6A (collision), or 0x6B")
        self.leds = self._initialize_leds(config.LED_COUNT)
        self._ports = {}
        self._drivers = {}
        self._found = []
        self._scan_error = None
        self._sampled = False
        self._joy_last = 255
        self._joy_counts = {contact: 0 for contact in CONTACTS}
        self._error = None
        self._fault = None
        self._started = None
        self.scan()

    def _initialize_leds(self, count):
        _integer(count, 0, 4, "LED_COUNT")
        if count == 0:
            return None
        leds = NeoPixel(Pin(9, Pin.OUT), count)
        leds.fill((0, 0, 0))
        leds.write()
        return leds

    def scan(self):
        """Scan I²C and cache the addresses for diagnostic polling."""
        try:
            self._found = self.i2c.scan()
            self._scan_error = None
        except OSError as exc:
            self._found = []
            self._scan_error = str(exc)
        self._drivers.clear()
        return self._found

    def _address(self, address):
        _integer(address, 0x08, 0x77, "I²C address")
        if self._collision and address == CHARGER:
            raise ValueError("The charger and IMU share 0x6A on this assembly")

    def read_regs(self, address, register, count=1):
        """Read up to 64 bytes from an I²C register.

        Args:
            address: Seven-bit target address.
            register: Eight-bit register number.
            count: Number of bytes to read, from 1 to 64.
        """
        self._address(address)
        _integer(register, 0, 255, "Register")
        return self.i2c.readfrom_mem(
            address, register, _integer(count, 1, 64, "Byte count")
        )

    def write_regs(self, address, register, data):
        """Write data to an I²C register.

        Args:
            address: Seven-bit target address.
            register: Eight-bit register number.
            data: Up to 64 bytes or space-separated hex.
        """
        self._address(address)
        _integer(register, 0, 255, "Register")
        payload = _bytes(data)
        if not payload:
            raise ValueError("Enter at least one data byte")
        self.i2c.writeto_mem(address, register, payload)
        return len(payload)

    def transfer(self, address, data=b"", count=0):
        """Send and receive bytes from a registerless I²C target.

        Args:
            address: Seven-bit target address.
            data: Outgoing bytes or space-separated hex.
            count: Number of bytes to read, up to 64. Use both data and a
                count for a repeated start.
        """
        self._address(address)
        _integer(count, 0, 64, "Byte count")
        payload = _bytes(data)
        if not (payload or count):
            raise ValueError("Supply write bytes, a read count, or both")
        if payload and self.i2c.writeto(address, payload, not count) != len(payload):
            raise OSError("I²C target did not acknowledge the full transfer")
        return self.i2c.readfrom(address, count) if count else b""

    def set_wiper(self, value):
        """Set MCP4017 wiper code from 0 to 127."""
        return self.transfer(WIPER, bytes((_integer(value, 0, 127, "Wiper"),)))

    def sample_charger(self):
        """Trigger one BQ25895 ADC conversion with existing settings."""
        control = self.read_regs(CHARGER, 0x02)[0]
        if not control & 0xC0:
            self.write_regs(CHARGER, 0x02, bytes((control | 0x80,)))
        self._sampled = True

    def get_charger_config(self):
        """Return the live BQ25895 input configuration."""
        return charger_config(self._read_charger)

    def set_charger_config(self, settings):
        """Apply selected BQ25895 input settings and return live readback.

        Args:
            settings: Updated fields from get_charger_config(), except the
                read-only vindpm_threshold_mv. Set vindpm_override_mv to
                None to select relative voltage regulation.
        """
        return apply_charger_config(
            self._read_charger,
            lambda reg, data: self.write_regs(CHARGER, reg, data),
            settings,
        )

    def _read_charger(self, register, count):
        return self.read_regs(CHARGER, register, count)

    def set_led(self, index, color):
        """Set one pixel (zero-based), or all pixels with index -1."""
        if self.leds is None:
            raise ValueError("Set LED_COUNT for the fitted LED chain")
        _integer(index, -1, self.config.LED_COUNT - 1, "Pixel")
        if len(color) != 3:
            raise ValueError("Supply three RGB channel values")
        rgb = tuple(_integer(channel, 0, 255, "RGB channel") for channel in color)
        if index == -1:
            self.leds.fill(rgb)
        else:
            self.leds[index] = rgb
        self.leds.write()

    def mq6_heat(self, on):
        """Switch the optional MQ-6 heater."""
        if on and not self.config.MQ6_FITTED:
            raise ValueError("Set MQ6_FITTED for the fitted heater")
        self.mq6_output(int(bool(on)))

    def uart(self, port, baud=115200, data=b"", count=0):
        """Send and receive up to 64 bytes over a UART header.

        Args:
            port: 0 for J6 or 1 for J7.
            baud: Serial bitrate.
            data: Outgoing bytes or space-separated hex.
            count: Maximum number of incoming bytes to return.
        """
        _integer(port, 0, 1, "UART port")
        _integer(baud, 300, 1_000_000, "Baud")
        _integer(count, 0, 64, "Byte count")
        payload = _bytes(data)
        if port not in self._ports or self._ports[port][0] != baud:
            tx, rx = ((16, 17), (22, 23))[port]
            serial = UART(
                port, baud, tx=Pin(tx), rx=Pin(rx), timeout=30, timeout_char=2
            )
            self._ports[port] = (baud, serial)
        serial = self._ports[port][1]
        if payload:
            serial.write(payload)
        return (serial.read(count) or b"") if count else b""

    def display_power(self, on):
        """Switch the VFD boost and start monitoring the VPP divider."""
        if not on:
            self.tube.power(False)
            self._started = None
            return
        if self.tube.enabled:
            return
        self._fault = None
        self._started = ticks_ms()
        self.tube.power(True)

    def start_display(self):
        """Start the display boost and alternating filament drive together."""
        self.tube.heat(True)
        self.display_power(True)

    def monitor_vpp(self):
        """Shut down the boost and filament if VPP exceeds 35 V."""
        if not self.tube.enabled:
            return
        vpp = self._volts("vpp") * 48
        if vpp > 35:
            self._fault = f"VPP reached {vpp:.1f} V (35 V limit)"
        elif ticks_diff(ticks_ms(), self._started) > 1500 and vpp < 10:
            self._fault = f"VPP reached only {vpp:.1f} V after startup"
        if self._fault:
            self.tube.stop()
            self._started = None
            print(f"[display] VPP shutdown: {self._fault}")

    def stop(self):
        """Turn off display, MQ-6 heater and addressable LEDs."""
        self.tube.stop()
        self._started = None
        self.mq6_heat(False)
        if self.leds is not None:
            self.set_led(-1, (0, 0, 0))

    def _volts(self, name):
        return sum(self.adcs[name].read_uv() for _ in range(4)) / 4_000_000

    def _analog_status(self):
        result = {
            "vbus_v": self._volts("vbus") * 5.7,
            "vpp_v": self._volts("vpp") * 48,
            "mq6_adc_v": None,
        }
        if self.config.MQ6_FITTED:
            value = self._volts("mq6")
            result["mq6_adc_v"] = value
            result["mq6_raw"] = self.adcs["mq6"].read_u16()
            if (
                self.config.MQ6_LOAD_OHMS
                and 0 < value < 3.3
                and result["mq6_raw"] < 65_000
            ):
                result["mq6_ohms_est"] = self.config.MQ6_LOAD_OHMS * (3.3 / value - 1)
        return result

    def poll_joystick(self):
        """Track all five joystick contacts and count their sampled press edges."""
        if JOYSTICK not in self._found:
            return
        try:
            self._joy_last = self._read_joystick()
            self._error = None
        except OSError as exc:
            self._error = str(exc)

    def _read_joystick(self):
        value = self.transfer(JOYSTICK, count=1)[0]
        for bit, name in enumerate(CONTACTS):
            mask = 1 << bit
            if (self._joy_last & mask) and not (value & mask):
                self._joy_counts[name] += 1
        return value

    def _device(self, address, read, fallback="No response"):
        if address not in self._found:
            return {"status": fallback}
        try:
            result = read()
        except (OSError, ValueError) as exc:
            return {"status": f"Read failed: {exc}"}
        return result if result is not None else {"status": "Conversion in progress"}

    def _i2c_snapshot(self):
        results = {
            "Charger": self._device(
                CHARGER,
                lambda: charger_status(self._read_charger, self._sampled),
            ),
            "HV trim": self._device(
                WIPER, lambda: {"wiper": self.transfer(WIPER, count=1)[0]}
            ),
            "Environment": self._device(
                ENVIRONMENT,
                lambda: sensor(self._drivers, "environment", self.i2c, ENVIRONMENT),
            ),
            "USB-C PD": {"status": "Not enabled in bench_config"},
            "Motion": {"status": "Not enabled in bench_config"},
        }
        if self.config.PD_FITTED:
            results["USB-C PD"] = self._device(
                PD,
                lambda: pd_status(
                    lambda register, count: self.read_regs(PD, register, count)
                ),
            )
        if self._collision:
            results["Motion"] = {"status": "Hardware address conflict at 0x6A"}
        elif self.config.IMU_ADDRESS:
            address = self.config.IMU_ADDRESS
            results["Motion"] = self._device(
                address,
                lambda: sensor(self._drivers, "imu", self.i2c, address),
            )
        return results

    def _joystick_status(self):
        if self._error:
            return {"status": f"Read failed: {self._error}"}
        if JOYSTICK not in self._found:
            return {"status": "No response"}
        contacts = {
            name: not bool(self._joy_last & (1 << bit))
            for bit, name in enumerate(CONTACTS)
        }
        return {"contacts": contacts, "presses": self._joy_counts.copy()}

    def status(self):
        """Read the current rails, input pins and fitted peripherals."""
        joystick_irq = not self.joy_irq()
        self.poll_joystick()
        devices = self._i2c_snapshot()
        devices["Joystick"] = self._joystick_status()
        if self.leds is not None:
            devices["LED output"] = {
                f"pixel_{index}": " ".join(str(channel) for channel in self.leds[index])
                for index in range(self.config.LED_COUNT)
            }
        return {
            "analog": self._analog_status(),
            "devices": devices,
            "addresses": [f"0x{address:02X}" for address in self._found],
            "scan_error": self._scan_error,
            "irq": {
                "charger": not self.chg_irq(),
                "joystick": joystick_irq,
                "imu": bool(self.imu_irq()),
            },
            "display": {
                "boost": self.tube.enabled,
                "filament": self.tube.filament,
                "fault": self._fault,
                "brightness": self.tube.brightness,
                "cells": self.tube.cells,
                "grids": self.tube.grids,
            },
            "mq6_heater": bool(self.mq6_output()),
            "led_count": self.config.LED_COUNT,
        }

    def show(self, text, duration_ms=3000, brightness=75):
        """Show text from the REPL, then shut down the display.

        Args:
            text: Tube glyphs and decimal points.
            duration_ms: Refresh duration, from 1 to 60,000 milliseconds.
            brightness: Slot brightness as an integer percentage.
        """
        _integer(duration_ms, 1, 60_000, "Duration")
        self.tube.show(text)
        self.tube.set_brightness(brightness)
        self.start_display()
        self.run_frames(duration_ms)

    def run_frames(self, duration_ms):
        """Refresh the VFD from the REPL for a fixed time, then shut it down."""
        _integer(duration_ms, 1, 60_000, "Duration")
        start = ticks_ms()
        try:
            while ticks_diff(ticks_ms(), start) < duration_ms:
                self.monitor_vpp()
                if self._fault:
                    raise RuntimeError(self._fault)
                self.tube.refresh()
                sleep_ms(1)
        finally:
            self.tube.stop()
            self._started = None
