"""Decode board-specific I²C devices without external MicroPython packages."""

from binascii import hexlify
from struct import unpack

from bme680 import Environment

CHARGER = 0x6A
PD = 0x20
JOYSTICK = 0x27
WIPER = 0x2F
ENVIRONMENT = 0x76
CONTACTS = ("CCW1", "CCW0", "push", "CW0", "CW1")
CHARGE_STATE = ("idle", "precharge", "fast charge", "complete")
INPUT_SOURCE = (
    "none",
    "USB SDP",
    "USB CDP",
    "USB DCP",
    "MaxCharge",
    "unknown",
    "nonstandard adapter",
    "OTG",
)


def charger_status(read, sampled):
    """Read BQ25895 state, faults, and the most recent on-chip ADC result."""
    state = read(0x0B, 1)[0]
    fault = read(0x0C, 1)[0]
    active_fault = read(0x0C, 1)[0]
    control = read(0x02, 1)[0]
    chip = read(0x14, 1)[0]
    result = {
        "input_source": INPUT_SOURCE[state >> 5],
        "charge_state": CHARGE_STATE[(state >> 3) & 3],
        "power_good": bool(state & 4),
        "system_minimum_regulation": bool(state & 1),
        "latched_fault": f"0x{fault:02X}",
        "active_fault": f"0x{active_fault:02X}",
        "part_code": (chip >> 3) & 7,
        "revision": chip & 3,
        "adc_busy": bool(control & 0x80) and not bool(control & 0x40),
    }
    if (sampled or control & 0x40) and not result["adc_busy"]:
        bat, sys, ts, vbus, current = read(0x0E, 5)
        result["battery_v"] = (2304 + (bat & 127) * 20) / 1000
        result["system_v"] = (2304 + (sys & 127) * 20) / 1000
        result["ts_pct"] = 21 + (ts & 127) * 0.465
        result["charger_input_v"] = (
            (2600 + (vbus & 127) * 100) / 1000 if vbus & 128 else None
        )
        result["charge_ma"] = (current & 127) * 50
        result["thermal_regulation"] = bool(bat & 128)
    return result


def pd_status(read):
    """Read TPS25751D mode and the length-prefixed status payloads."""
    mode = read(0x03, 5)
    if mode[0] != 4:
        raise ValueError(f"Unexpected TPS25751D mode length {mode[0]}")
    state = mode[1:].decode("ascii").strip()
    result = {"mode": state}
    if state == "APP":
        power = read(0x3F, 3)
        if power[0] != 2:
            raise ValueError(f"Unexpected TPS25751D power status length {power[0]}")
        result["power_status"] = hexlify(power[1:]).decode()
        result["power_connected"] = bool(power[1] & 1)
        result["status"] = hexlify(read(0x1A, 5)[1:]).decode()
    return result


class Motion:
    """Read LSM6DS3/LSM6DS3TR-C acceleration, angular rate and die temperature."""

    def __init__(self, read, write):
        self.read = read
        identity = read(0x0F, 1)[0]
        if identity not in (0x69, 0x6A):
            raise ValueError(f"Unexpected LSM6DS3 WHO_AM_I 0x{identity:02X}")
        self.temperature_lsb = 16 if identity == 0x69 else 256
        write(0x12, b"\x44")  # Block data update and register auto-increment.
        write(0x10, b"\x40\x40")  # 104 Hz, ±2 g, ±245/250 dps.
        write(0x0D, b"\x01")  # Accelerometer data-ready on INT1.

    def sample(self):
        """Return the most recent six axes and temperature in engineering units."""
        temp, gx, gy, gz, ax, ay, az = unpack("<7h", self.read(0x20, 14))
        return {
            "temperature_c": 25 + temp / self.temperature_lsb,
            "accel_g": [axis * 0.000061 for axis in (ax, ay, az)],
            "gyro_dps": [axis * 0.00875 for axis in (gx, gy, gz)],
        }


def sensor(drivers, name, bus, address):
    """Initialize an optional sensor once and return its current sample."""
    if name not in drivers:
        driver = Motion if name == "imu" else Environment
        drivers[name] = driver(
            lambda register, count: bus.readfrom_mem(address, register, count),
            lambda register, data: bus.writeto_mem(address, register, data),
        )
    device = drivers[name]
    return device.sample() if name == "imu" else device.read_ready()
