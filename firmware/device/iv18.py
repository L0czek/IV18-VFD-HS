"""IV-18 tube multiplexing and ESP32-C6 hardware filament drive."""

from time import sleep_us  # ty: ignore[unresolved-import]  # MicroPython timing.

from machine import PWM, Pin, SoftSPI, mem32  # ty: ignore[unresolved-import]  # MicroPython.

# ESP32-C6 GPIO7/GPIO15 output selectors and LEDC registers.
FILAMENT_OUTPUT_SELECTORS = (0x60091570, 0x60091590)
GPIO_LATCH_OUTPUT = (1 << 9) | 128  # GPIO controls data and output enable.
LEDC_CHANNEL_BASE = 0x60007000
LEDC_TIMER_BASE = 0x600070A0
FILAMENT_HZ = 20_000
FILAMENT_DUTY = 31_457  # 48% per polarity leaves about 1 us between pulses.

# HV5812 OUT1 is LSB. First bit sent moves to OUT20 after 20 clocks.
SEGMENTS = {name: 1 << bit for bit, name in enumerate(".GFEDCBA")}
GRIDS = {f"D{digit}": 1 << (17 - digit) for digit in range(1, 10)}
TUBE_PINS = {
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
}
GLYPHS = {
    "0": "ABCDEF",
    "1": "BC",
    "2": "ABDEG",
    "3": "ABCDG",
    "4": "BCFG",
    "5": "ACDFG",
    "6": "ACDEFG",
    "7": "ABC",
    "8": "ABCDEFG",
    "9": "ABCDFG",
    "A": "ABCEFG",
    "B": "CDEFG",
    "C": "ADEF",
    "D": "BCDEG",
    "E": "ADEFG",
    "F": "AEFG",
    "H": "BCEFG",
    "L": "DEF",
    "P": "ABEFG",
    "U": "BCDEF",
    "-": "G",
    "_": "D",
    " ": "",
}


def encode_text(text):
    """Return left-to-right segment strings for the special grid and eight digits."""
    if len(text) > 18 or any(ord(char) > 127 for char in text):
        raise ValueError("Use up to nine ASCII glyphs, plus decimal points")
    digits = []
    for char in text.upper():
        if char == "." and digits and "." not in digits[-1]:
            digits[-1] += "."
        elif char == "." or char in GLYPHS:
            digits.append("." if char == "." else GLYPHS[char])
        else:
            raise ValueError(f"Unsupported glyph {char!r}")
    if len(digits) > 9:
        raise ValueError("The tube has nine grid positions")
    digits = [""] * (9 - len(digits)) + digits
    if any(segment not in "G." for segment in digits[0]):
        raise ValueError("The leftmost grid supports only minus and dot")
    return digits


class Tube:
    """Control the boost, filament, text, and individual tube electrodes."""

    def __init__(self):
        self.hv = Pin(4, Pin.OUT, value=1)
        self.blank = Pin(20, Pin.OUT, value=1)
        self.f1 = Pin(7, Pin.OUT, value=0)
        self.f2 = Pin(15, Pin.OUT, value=0)
        for selector in FILAMENT_OUTPUT_SELECTORS:
            mem32[selector] = GPIO_LATCH_OUTPUT
        self.strobe = Pin(21, Pin.OUT, value=0)
        self.clock = Pin(19, Pin.OUT, value=0)
        self.data = Pin(18, Pin.OUT, value=0)
        self.spi = SoftSPI(
            baudrate=500_000,
            polarity=0,
            phase=0,
            sck=self.clock,
            mosi=self.data,
            miso=Pin(14, Pin.IN),
        )
        self.enabled = False
        self.filament = False
        self.brightness = 75
        self.cells = [""] * 9
        self.grids = [False] * 9
        self._filament_pwm = [None, None]

    def show(self, text):
        """Show right-aligned text with periods attached to the preceding glyph."""
        self.cells = encode_text(text)
        self.grids = [bool(cell) for cell in self.cells]

    def set_electrode(self, name, on, grid=1):
        """Set a segment or grid in the multiplexed test pattern.

        Args:
            name: A segment A–G or '.', or a grid name D1–D9.
            on: True to enable the electrode.
            grid: Digit position for a segment command, from 1 to 9.
        """
        if name in GRIDS:
            self.grids[9 - int(name[1])] = bool(on)
            return
        if name not in SEGMENTS or type(grid) is not int or not 1 <= grid <= 9:
            raise ValueError("Use segment A–G or '.' and grid 1–9")
        current = self.cells[9 - grid].replace(name, "")
        self.cells[9 - grid] = current + name if on else current
        if on:
            self.grids[9 - grid] = True

    def set_pin(self, pin, on, grid=1):
        """Apply an electrode operation using the physical tube glass pin number."""
        if type(pin) is not int or pin not in TUBE_PINS:
            raise ValueError("Use an electrode pin listed in TUBE_PINS")
        self.set_electrode(TUBE_PINS[pin], on, grid)

    def pattern(self, grid, segments):
        """Replace the display buffer with one grid's segments for probing."""
        if type(grid) is not int or not 1 <= grid <= 9:
            raise ValueError("Use grid 1–9")
        if any(segment not in SEGMENTS for segment in segments):
            raise ValueError("Use segment letters A–G and '.'")
        self.cells = [""] * 9
        self.cells[9 - grid] = "".join(name for name in SEGMENTS if name in segments)
        self.grids = [slot == 9 - grid for slot in range(9)]

    def power(self, on):
        """Enable or shut down the VPP boost independently of the filament."""
        self.blank(1)
        self.hv(0 if on else 1)
        self.enabled = bool(on)

    def heat(self, on):
        """Switch the continuous alternating filament drive.

        Args:
            on: True to enable the H-bridge waveform or False to leave it off.
        """
        if not on:
            # Set both inputs low before releasing their LEDC channels for reuse.
            for selector in FILAMENT_OUTPUT_SELECTORS:
                mem32[selector] = GPIO_LATCH_OUTPUT
            try:
                self._stop_filament_channel(0)
            finally:
                self._stop_filament_channel(1)
            self.filament = False
        elif not self.filament:
            try:
                self._start_filament()
            except BaseException:
                self.heat(False)
                raise
            self.filament = True

    def _stop_filament_channel(self, index):
        pwm = self._filament_pwm[index]
        if pwm is not None:
            pwm.deinit()
            self._filament_pwm[index] = None

    def _start_filament(self):
        first_pwm = PWM(self.f1, freq=FILAMENT_HZ, duty_u16=0)
        self._filament_pwm[0] = first_pwm
        second_pwm = PWM(self.f2, freq=FILAMENT_HZ, duty_u16=0)
        self._filament_pwm[1] = second_pwm

        first, second = (
            mem32[selector] & 0xFF for selector in FILAMENT_OUTPUT_SELECTORS
        )
        if first == second or max(first, second) >= 6:
            raise RuntimeError("Filament pins must use distinct ESP32-C6 LEDC channels")
        first_config = LEDC_CHANNEL_BASE + 0x14 * first
        second_config = LEDC_CHANNEL_BASE + 0x14 * second
        timer = mem32[first_config] & 0b11
        if timer != (mem32[second_config] & 0b11):
            raise RuntimeError("Filament PWM channels must share an LEDC timer")
        resolution = mem32[LEDC_TIMER_BASE + 8 * timer] & 0x1F
        if resolution == 0:
            raise RuntimeError("Filament LEDC timer has no duty resolution")

        # HPOINT starts IN2 half a period after IN1. duty_u16 commits the phase
        # and duty together. Both channels idle low when MicroPython stops PWM.
        mem32[second_config + 4] = 1 << (resolution - 1)
        first_pwm.duty_u16(FILAMENT_DUTY)
        second_pwm.duty_u16(FILAMENT_DUTY)

    def stop(self):
        """Blank the VFD and turn off the boost and filament outputs."""
        try:
            self.power(False)
        finally:
            self.heat(False)

    def set_brightness(self, percent):
        """Set the illuminated fraction of each fixed-length grid slot."""
        if type(percent) is not int or not 0 <= percent <= 100:
            raise ValueError("Brightness must be an integer from 0 to 100")
        self.brightness = percent

    def _latch(self, word):
        # Four leading zeros are discarded by the 20-bit shift chain.
        self.spi.write(word.to_bytes(3, "big"))
        sleep_us(1)
        self.strobe(1)
        sleep_us(1)
        self.strobe(0)

    def _slot(self, index, segments):
        dwell = self.brightness * 8 if self.enabled and self.grids[index] else 0
        if dwell:
            electrode = sum(SEGMENTS[name] for name in segments)
            self._latch((1 << (index + 8)) | electrode)
            self.blank(0)
            sleep_us(dwell)
            self.blank(1)
        sleep_us(900 - dwell)

    def refresh(self):
        """Scan one display frame and leave the grids and segments blanked."""
        if not self.enabled:
            return
        try:
            for index, segments in enumerate(self.cells):
                self._slot(index, segments)
        finally:
            self.blank(1)
