"""BME680 forced measurements with factory trimming.

Compensation formulas and trim layout adapted from Bosch's BME68x Sensor API.
See ../LICENSE.Bosch for copyright and redistribution terms.
"""

from struct import unpack_from


def _s8(value):
    return value - 256 if value & 128 else value


def _adc20(data, index):
    return (data[index] << 12) | (data[index + 1] << 4) | (data[index + 2] >> 4)


class Environment:
    """Read compensated temperature, pressure, humidity and gas resistance."""

    def __init__(self, read, write):
        self.read = read
        self.write = write
        if read(0xD0, 1) != b"\x61":
            raise ValueError("Unexpected BME680 chip ID")
        self.high_gas = read(0xF0, 1) == b"\x01"
        trims = read(0x8A, 23) + read(0xE1, 14) + read(0x00, 5)
        self._load_trims(trims)
        self.start()

    def _load_trims(self, c):
        self.t = unpack_from("<H", c, 31) + unpack_from("<hb", c)
        self.p = (
            unpack_from("<Hhb", c, 4)
            + unpack_from("<hh", c, 10)
            + (_s8(c[15]), _s8(c[14]))
            + unpack_from("<hhB", c, 18)
        )
        self.h = (
            (c[25] << 4) | (c[24] & 15),
            (c[23] << 4) | (c[24] >> 4),
        ) + unpack_from("<bbbBb", c, 26)
        self.range_error = _s8(c[41] & 0xF0) / 16
        heater_gain = (_s8(c[35]) / 16 + 49) * (
            1 + (unpack_from("<h", c, 33)[0] * 0.0005 / 32768 + 0.00235) * 300
        )
        ambient = _s8(c[36]) * 25 / 1024
        trim = 4 / (4 + ((c[39] >> 4) & 3)) / (1 + _s8(c[37]) * 0.002)
        heater = min(255, max(0, int(3.4 * ((heater_gain + ambient) * trim - 25))))
        self.write(0x5A, bytes((heater,)))
        self.write(0x64, b"\x59")  # 100 ms heater profile 0.
        self.write(0x71, b"\x20" if self.high_gas else b"\x10")
        self.write(0x72, b"\x01")  # Humidity oversampling x1.

    def start(self):
        """Start a forced sample with temperature and pressure oversampling x2."""
        self.write(0x74, b"\x49")

    def read_ready(self):
        """Return the latest fresh sample and start the next conversion."""
        data = self.read(0x1D, 17)
        if not data[0] & 0x80:
            return None
        temperature = self._temperature(_adc20(data, 5))
        gas_index = 15 if self.high_gas else 13
        gas_flags = data[gas_index + 1]
        gas_valid = (gas_flags & 0x30) == 0x30
        result = {
            "temperature_c": temperature,
            "pressure_hpa": self._pressure(_adc20(data, 2), temperature * 5120) / 100,
            "humidity_pct": self._humidity((data[8] << 8) | data[9], temperature),
            "gas_heater_stable": bool(gas_flags & 0x10),
            "gas_ohms": None,
        }
        if gas_valid:
            adc = (data[gas_index] << 2) | (gas_flags >> 6)
            result["gas_ohms"] = self._gas(adc, gas_flags & 15)
        self.start()
        return result

    def _temperature(self, adc):
        t1, t2, t3 = self.t
        delta = adc / 131072 - t1 / 8192
        return (8 * delta * t2 + delta * delta * t3 * 16) / 5120

    def _pressure(self, adc, t_fine):
        p1, p2, p3, p4, p5, p6, p7, p8, p9, p10 = self.p
        temperature = t_fine / 2 - 64000
        offset = (temperature**2 * p6 / 131072 + temperature * p5 * 2) / 4
        offset += p4 * 65536
        gain = (p3 * temperature**2 / 16384 + p2 * temperature) / 524288
        gain = (1 + gain / 32768) * p1
        if int(gain) == 0:
            raise ValueError("Invalid BME680 pressure trim")
        pressure = (1048576 - adc - offset / 4096) * 6250 / gain
        correction = p9 * pressure**2 / 2147483648 + pressure * p8 / 32768
        correction += (pressure / 256) ** 3 * p10 / 131072 + p7 * 128
        return pressure + correction / 16

    def _humidity(self, adc, temp):
        h1, h2, h3, h4, h5, h6, h7 = self.h
        value = (adc - h1 * 16 - h3 * temp / 2) * h2 / 262144
        value *= 1 + h4 * temp / 16384 + h5 * temp**2 / 1048576
        value += (h6 / 16384 + h7 * temp / 2097152) * value**2
        return min(100, max(0, value))

    def _gas(self, adc, sensor_range):
        if self.high_gas:
            return 1e6 * (262144 >> sensor_range) / (4096 + 3 * (adc - 512))
        k1 = {5: -1, 7: -0.8, 10: -0.2, 11: -0.5, 13: -1}
        k2 = {4: 0.1, 5: 0.7, 7: -0.8, 8: -0.1}
        gain = (1340 + 5 * self.range_error) * (1 + k1.get(sensor_range, 0) / 100)
        scale = (1 + k2.get(sensor_range, 0) / 100) * (1 << sensor_range)
        return 8000000 / (scale * (1 + (adc - 512) / gain))
