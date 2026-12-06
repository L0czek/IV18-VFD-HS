"""IV-18 tube output mapping and cooperative 1:9 multiplexing."""

from time import sleep_us

from machine import Pin, SoftSPI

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
        self._phase = False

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
        """Enable alternating filament drive during refresh frames."""
        self.f1(0)
        self.f2(0)
        self.filament = bool(on)

    def stop(self):
        """Blank the VFD and turn off the boost and filament outputs."""
        self.power(False)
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
        """Scan one frame, ending with both filament inputs low and outputs blanked."""
        if not (self.enabled or self.filament):
            return
        try:
            for index, segments in enumerate(self.cells):
                if self.filament:
                    self.f1(0)
                    self.f2(0)
                    self._phase = not self._phase
                    (self.f1 if self._phase else self.f2)(1)
                self._slot(index, segments)
        finally:
            self.blank(1)
            self.f1(0)
            self.f2(0)
