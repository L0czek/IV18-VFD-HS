"""Decode board-specific I²C devices without external MicroPython packages."""

from binascii import hexlify
from struct import unpack

from bme680 import Environment

CHARGER = 0x6A
CHARGER_INPUT_FLAGS = {
    "ilim_enabled": (0x00, 0x40),
    "ico_enabled": (0x02, 0x10),
    "auto_dpdm_enabled": (0x02, 0x01),
}
CHARGER_STEPPED_SETTINGS = {
    "input_current_ma": (0x00, 0x3F, 100, 3250, 50),
    "vindpm_offset_mv": (0x01, 0x1F, 0, 3100, 100),
}
CHARGER_WATCHDOG_SECONDS = (0, 40, 80, 160)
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
    dpm = read(0x13, 1)[0]
    result["voltage_dpm_active"] = bool(dpm & 0x80)
    result["current_dpm_active"] = bool(dpm & 0x40)
    if control & 0x10:
        result["ico_limit_ma"] = 100 + (dpm & 0x3F) * 50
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


def charger_config(read):
    """Decode the BQ25895 input configuration from its live registers.

    Args:
        read: Register reader accepting a register number and byte count.

    Returns:
        Input settings in mA, mV, and seconds. A null voltage override
        indicates relative VINDPM mode.
    """
    registers = {reg: read(reg, 1)[0] for reg in (0x00, 0x01, 0x02, 0x07, 0x0D)}
    voltage = registers[0x0D]
    threshold = 2600 + (voltage & 0x7F) * 100
    result = {
        "input_current_ma": 100 + (registers[0x00] & 0x3F) * 50,
        "vindpm_override_mv": threshold if voltage & 0x80 else None,
        "vindpm_threshold_mv": threshold,
        "vindpm_offset_mv": (registers[0x01] & 0x1F) * 100,
        "watchdog_s": CHARGER_WATCHDOG_SECONDS[(registers[0x07] >> 4) & 3],
    }
    for key, (reg, mask) in CHARGER_INPUT_FLAGS.items():
        result[key] = bool(registers[reg] & mask)
    return result


def _step_code(value, lower, upper, step, key):
    if type(value) is not int or not lower <= value <= upper or (value - lower) % step:
        raise ValueError(
            f"{key} must be an integer from {lower} to {upper} in steps of {step}"
        )
    return (value - lower) // step


def _charger_setting(key, value):
    if key in CHARGER_INPUT_FLAGS:
        if type(value) is not bool:
            raise ValueError(f"{key} must be true or false")
        register, mask = CHARGER_INPUT_FLAGS[key]
        return register, mask, mask if value else 0
    if key in CHARGER_STEPPED_SETTINGS:
        register, mask, lower, upper, step = CHARGER_STEPPED_SETTINGS[key]
        return register, mask, _step_code(value, lower, upper, step, key)
    if key == "vindpm_override_mv":
        if value is None:
            return 0x0D, 0x80, 0
        code = _step_code(value, 3900, 15300, 100, key) + 13
        return 0x0D, 0xFF, 0x80 | code
    if key == "watchdog_s":
        if type(value) is not int or value not in CHARGER_WATCHDOG_SECONDS:
            raise ValueError("watchdog_s must be 0, 40, 80, or 160")
        return 0x07, 0x30, CHARGER_WATCHDOG_SECONDS.index(value) << 4
    raise ValueError(f"Unknown charger setting {key}")


def apply_charger_config(read, write, settings):
    """Validate and apply a partial BQ25895 input configuration.

    Args:
        read: Register reader accepting a register number and byte count.
        write: Register writer accepting a register number and bytes.
        settings: Dictionary of input settings to change.

    Returns:
        The configuration read back from the charger.
    """
    if not isinstance(settings, dict):
        raise ValueError("Charger settings must be an object")
    changes = {}
    for key, value in settings.items():
        register, mask, bits = _charger_setting(key, value)
        previous_mask, previous_bits = changes.get(register, (0, 0))
        changes[register] = previous_mask | mask, previous_bits | bits
    before = {reg: read(reg, 1)[0] for reg in changes}
    for reg in (0x07, 0x01, 0x02, 0x00, 0x0D):
        if reg not in changes:
            continue
        mask, bits = changes[reg]
        updated = (before[reg] & ~mask) | bits
        if updated != before[reg]:
            if reg == 0x02:
                updated &= ~0x82  # Do not reissue CONV_START or FORCE_DPDM.
            try:
                write(reg, bytes((updated,)))
            except OSError as exc:
                raise OSError(
                    f"BQ25895 register 0x{reg:02X} write failed. Read settings again. {exc}"
                ) from exc
    return charger_config(read)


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
