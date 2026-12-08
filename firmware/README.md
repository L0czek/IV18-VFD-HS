# IV-18 firmware

## Run the MicroPython bench

The ESP32 hosts a browser dashboard on its own Wi-Fi network. The USB REPL uses
the same control methods. The VFD boost, filament, and MQ-6 heater start off.

1. Install the [ESP32_GENERIC_C6 MicroPython v1.29.0 image](https://micropython.org/download/ESP32_GENERIC_C6/)
   if your board does not already run MicroPython. Download the full `.bin` and
   substitute its filename and your USB port below. Flashing replaces the
   existing firmware. Back up any files you need first.

   ```bash
   uvx esptool==5.7.0 --chip esp32c6 --port /dev/ttyACM0 write-flash 0 ESP32_GENERIC_C6-1.29.0.bin
   ```

2. Set the fitted options in [bench_config.py](device/bench_config.py). Leave
   `PD_FITTED` false for a BQ25895-only build. Set `IMU_ADDRESS` to `0x6A` if
   the onboard IMU is fitted with the original strap. Firmware blocks charger
   and IMU transactions in this case. Set `0x6B` only after changing the
   hardware strap. Set `LED_COUNT`, `MQ6_FITTED`, and the measured R4 value
   (`MQ6_LOAD_OHMS`) as applicable. The BME680, joystick expander, and trim
   pot are discovered on the bus.
3. From the repository root, copy the device files to the MicroPython
   filesystem. Open the serial console and tap SW1 to see the startup output.

   ```bash
   uvx mpremote==1.29.0 connect /dev/ttyACM0 fs cp firmware/device/*.py \
     firmware/device/index.html firmware/device/app.js firmware/device/style.css :
   uvx mpremote==1.29.0 connect /dev/ttyACM0 repl
   ```

4. Join **IV18-Bench** using the password printed on the serial console. Open
   the printed HTTP address, usually `http://192.168.4.1/`. The board
   generates a new password each time the dashboard starts.

### Dashboard

- **Display.** Enter text and select **Show** to fill the display buffer.
  **Start display** enables the boost and filament together. **Filament**
  enables the heater on its own, and **Boost** enables the high-voltage
  supply on its own. The board scans the display in the background and
  generates the filament waveform in hardware. Both continue after the
  browser closes. The leftmost grid supports minus and dot, and periods in
  text attach to the preceding character.
- **Readouts.** View the GPIO ADC rails, MQ-6 sense voltage and optional resistance
  estimate, charger state and faults, environmental and accelerometer/gyro
  data, joystick contacts and press counts, PD controller mode, and HV trim
  wiper. Use **Sample charger ADC** for battery voltage, system voltage,
  charger-input voltage, TS ratio, and charge current. Use **Scan I²C** after a
  change in attached devices.
- **Charger input limits.** Select **Read settings**, edit the fields, and
  select **Apply changes**. The form shows the register readback. The Charger
  readout shows whether voltage or current regulation is active and reports
  the ICO current limit when ICO is enabled.
- **Manual I/O.** Set a grid pattern or toggle an individual glass pin. Use the
  I²C console for register reads, register writes, and registerless
  transactions, including write-then-read with a repeated start. Use
  **WS2812B output** for a single LED or the whole chain. UART0/J6 and
  UART1/J7 support byte transfers. To test loopback, connect pin 1 to pin 2
  on the UART header and exchange a short hex payload with the same read
  count. USB Serial/JTAG remains the REPL connection.
- **Stop outputs** blanks the VFD and switches off its boost, its filament,
  the MQ-6 heater, and the configured LEDs. Check VPP readout before handling
  the display circuit. To stop the dashboard and enter the REPL, press
  Ctrl-C on USB.

The VPP monitor stops the display if it measures above 35 V or below 10 V
after 1.5 s of boost operation. It is a slow bring-up check. On builds with
TPS25751D, the dashboard reads its mode and status registers. PD negotiation
and source-mode tests require a board-specific TPS25751D configuration
bundle. The bench firmware leaves that configuration untouched. See the VBUS
divider limit below before testing higher-voltage profiles.
[TPS25751D host interface and patch loading](https://www.ti.com/lit/ug/slvucr8a/slvucr8a.pdf)

### Diagnose resets on Filament or Boost

Open the USB serial console as in step 3 and capture a boot and one button
press with the other output off. Repeat from a fresh boot for the other
button. The reset reason and `[display]` messages are printed on serial.

| Last event before the symptom | What to check |
| --- | --- |
| `action boost [True] begin` with no `action boost complete` | GPIO4 enables the LM3478 inside the command. Trigger the scope on falling HV_EN at TP10. |
| `action filament [True] begin` with no `action filament complete` | The command starts the H-bridge waveform. Trigger on GPIO7 or GPIO15 rising. |
| `VPP check begin` with no `refresh begin` | Check the serial traceback and rails. With boost on, the loop samples the VPP ADC before it refreshes the tube. |
| `VPP shutdown` | The firmware turned both outputs off and logged the measured limit violation. A new boot line is separate evidence of a reset. |
| New `[boot]` line, watchdog message, or panic | Keep the ROM reset line and any traceback. MicroPython v1.29 groups power-on and brownout as `PWRON_RESET` and software reset and panic as `HARD_RESET`. |

Use a single-shot scope capture of TP5 (+3.3 V) and U11 pin 2
(ESP32 CHIP_PU), then compare TP6 (VSYS) and TP4 (+5 V/charger PMID) for
each button. Trigger on CHIP_PU falling to catch a supervisor reset. U11
monitors +3.3 V at a nominal 3.08 V threshold. If CHIP_PU falls while
3.3 V at U11 is steady, check its manual-reset input at pin 3. Check TP3
(USB VBUS after F1) for input sag and TP1 for actual VPP. The browser ADC
readouts can miss startup transients and have no input for TP4 or TP5.
If USB disconnects during reset, capture UART0 TX on J6.1 with a 3.3 V
serial adapter and connect ground at J6.3. Keep the adapter's power lead
disconnected. [MAX811 datasheet](https://www.analog.com/media/en/technical-documentation/data-sheets/MAX811-MAX812.pdf)

To repeat with the dashboard and Wi-Fi off, enter the REPL with Ctrl-C.
Set brightness to zero to isolate supply startup from grid switching.
Run one of the following REPL lines per capture. `run_frames` stops both
outputs on exit.

```python
board.stop()
board.tube.set_brightness(0)
board.tube.heat(True); board.run_frames(250)  # Filament only
board.display_power(True); board.run_frames(250)  # Boost only
```

For a filament-only reset, switch power off and check continuity from
the DRV8837 outputs to glass pins 1 and 13, tube orientation, and shorts
to adjacent electrodes. If the tube is removable, compare a capture with
it disconnected. View HEATER_A minus HEATER_B with a differential probe
or two ground-referenced channels. Attach scope grounds to board ground.
At 5 V, expect roughly +5 V and −5 V pulses, alternating every 25 µs,
with about 1 µs off between them. Measure differential RMS across several
cycles with the tube connected. Verify that both control inputs go low
when the filament is switched off.
For a boost-only reset, compare TP1 and TP4 with the display blank. Check
L2 saturation current, Q2 and D4 orientation, R13 (40 mΩ), C52, and the
RV4/R10/R11 feedback network. The PCB drives FA/SD directly to ground
through U16 when enabled. TI specifies a resistor from FA/SD to ground
to program the switching frequency. Check TP9 and the switching waveform
against the fitted circuit. With boost disabled, the L2/D4 path can still
feed VPP from PMID. Verify TP1 before handling the display circuit.
[LM3478 datasheet](https://www.ti.com/lit/ds/symlink/lm3478.pdf)

### USB REPL

After Ctrl-C, the startup script leaves `board` and `serve` available. In a
fresh REPL, run `from main import board, serve`. The examples below use the
same control methods as the dashboard.

```python
board.show("-12.34", duration_ms=4000, brightness=60)
board.tube.pattern(1, "ABCDEFG.")
board.tube.set_pin(12, False, grid=1)  # physical glass pin 12 is segment A
board.start_display()
board.run_frames(3000)               # scans the buffer and then powers it down

print(board.status())
print(board.scan())
print(board.read_regs(0x6A, 0x0B))
board.sample_charger()
print(board.get_charger_config())
print(board.transfer(0x27, count=1))  # PCF8574 registerless read
board.set_wiper(64)
print(board.uart(1, 115200, "55 AA", count=2))
board.stop()
serve(board)                         # start the dashboard again
```

Use `board.write_regs(address, register, data)` for register-based devices.
It writes the register byte followed by the supplied data. Use
`board.transfer(address, data, count)` for raw devices or protocols that carry
their own length field. Data can be Python bytes or space-separated hex.
For example, after enabling the fitted LED chain, `board.set_led(-1, (0, 10, 5))`
lights all configured pixels. Switch the optional heater with
`board.mq6_heat(True)` and `board.mq6_heat(False)`.

### BQ25895 input configuration

The dashboard and USB REPL read and change the charger registers directly.
The setter accepts a partial update and returns the configuration read back
from the chip.

```python
print(board.set_charger_config({
    "input_current_ma": 500,
    "ilim_enabled": False,
    "ico_enabled": False,
    "vindpm_override_mv": 3900,
}))
print(board.set_charger_config({"vindpm_override_mv": None, "vindpm_offset_mv": 500}))
```

| Setting | Values and effect |
| --- | --- |
| `input_current_ma` | 100–3250 mA in 50 mA steps. Programs the charger's current ceiling. |
| `ilim_enabled` | Enables or disables the external ILIM pin clamp. |
| `ico_enabled` | Enables or disables the input current optimizer. Disable it for a fixed programmed current ceiling. |
| `vindpm_override_mv` | Fixed voltage threshold, 3900–15300 mV in 100 mV steps. Use `None` or clear the dashboard field for automatic mode. |
| `vindpm_offset_mv` | 0–3100 mV in 100 mV steps. Adjusts the threshold the chip calculates in automatic mode when input power is reconnected. |
| `auto_dpdm_enabled` | Controls automatic input source detection on the BQ25895. Detection can rewrite the programmed current ceiling on reconnect. |
| `watchdog_s` | 0 (disabled), 40, 80, or 160 seconds. The firmware does not service the charger watchdog. Expiry can restore some settings, including the ILIM pin clamp. |

`vindpm_threshold_mv` reports the voltage threshold at readback. The lowest
programmable threshold is 3900 mV. Voltage and current regulation remain
active in hardware. Choose a current ceiling within the supply and board
ratings, especially with the ILIM pin clamp disabled. Settings live in
charger registers and may reset when the charger loses power. If an I²C write
fails, read the settings again to see which changes took effect.
[BQ25895 datasheet, §§ 8.2.3–8.2.6, 8.3.1, and 8.4](https://www.ti.com/lit/ds/symlink/bq25895.pdf)

### Host verification

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --no-project python -m unittest discover -s firmware/tests
```

The host suite simulates the peripheral boundaries. On the assembled board,
verify tube orientation, VPP and filament waveforms, sensor readings, UART
loopback and the chosen charger configuration. Bosch compensation code is
credited in [LICENSE.Bosch](LICENSE.Bosch).

## Hardware reference

U3 is an **ESP32-C6-WROOM-1** powered from the board's 3.3 V rail. Use the
**GPIO** column in firmware. The **U3 pad** column is the physical module pin
number for schematic and bench work.

## ESP32 pin map

| GPIO | U3 pad | Schematic net or function | Connected hardware |
| --- | ---: | --- | --- |
| GPIO0 | 8 | `ETANOL_SENSE_ADC` / ADC1_CH0 | MQ-6 (U13) sensing node, R4 load, TP7, J4.12 / J5.11 |
| GPIO1 | 9 | `IMU_INT0` | LSM6DS3 (U15) **INT1**, J4.8 / J5.7 |
| GPIO2 | 27 | VBUS sense / ADC1_CH2 | USB VBUS divider R23/R24 and C23 |
| GPIO3 | 26 | VPP sense / ADC1_CH3 | VFD high-voltage divider R22/R28 and C18 |
| GPIO4 | 4 | `HV_EN` | LM3478 (U7) boost control through U16. Low enables switching, high shuts it down. |
| GPIO5 | 5 | `CHG_INT` | Active-low BQ25895 (U2) interrupt shared with TPS25751D (U6) when fitted |
| GPIO6 | 6 | `JOYSTICK_INT` | Active-low PCF8574 (U19) interrupt |
| GPIO7 | 7 | `F_PWM` | DRV8837 (U9) filament H-bridge IN1 |
| GPIO8 | 10 | `ETANOL_SENSOR_HEAT` | Q1 gate through R5 (100 Ω), with R8 (10 kΩ) pull-down. High powers the MQ-6 heater. |
| GPIO9 | 15 | `WS2812B_DATA` | Direct data to the first of four 5 V WS2812B LEDs, D3 → D5 → D6 → D7 |
| GPIO10 | 11 | `SDA` | Shared I²C data, J4.6 / J5.5 |
| GPIO11 | 12 | `SCL` | Shared I²C clock, J4.4 / J5.3 |
| GPIO12 | 13 | `PRE_USB_D-` | Native USB Serial/JTAG D− to USB-C J8 through U8 |
| GPIO13 | 14 | `PRE_USB_D+` | Native USB Serial/JTAG D+ to USB-C J8 through U8 |
| GPIO15 | 23 | `F_EN` | DRV8837 (U9) filament H-bridge IN2 |
| GPIO16 | 25 | `UART0_TX` | 3.3 V UART0 TX, J6.1 through U17 |
| GPIO17 | 24 | `UART0_RX` | 3.3 V UART0 RX, J6.2 through U17 |
| GPIO18 | 16 | `VFD_MOSI` | HV5812 DATA IN through U10 A1/B1 |
| GPIO19 | 17 | `VFD_CLK` | HV5812 CLOCK through U10 A2/B2 |
| GPIO20 | 18 | `VFD_BLANK` | HV5812 BLANKING through U10 A3/B3 |
| GPIO21 | 19 | `VFD_STROBE` | HV5812 STROBE through U10 A4/B4 |
| GPIO22 | 20 | `UART1_TX` | 3.3 V UART1 TX, J7.1 through U18 |
| GPIO23 | 21 | `UART1_RX` | 3.3 V UART1 RX, J7.2 through U18 |

- U3 pad 3 is `EN/CHIP_PU`, driven by the MAX811 reset supervisor (U11). SW1
  pulls the supervisor's manual-reset input low. Pad 22 is NC.
- GPIO4, GPIO5, GPIO8, GPIO9 and GPIO15 are reset strapping pins. GPIO9 high
  selects normal boot. Joint download mode requires GPIO9 low and GPIO8 high
  at reset. SW1 controls reset only. Check strap levels during bring-up,
  especially with the MQ-6 heater circuit on GPIO8. [Espressif module datasheet](https://documentation.espressif.com/esp32-c6-wroom-1_wroom-1u_datasheet_en.pdf)
- J6.3 and J7.3 are ground. Pin 4 of each header connects to `VBUS_FUSED` only
  if its normally open jumper (JP1 or JP2) is bridged.
- `IMU_INT1` is available on J4.10 / J5.9 with no ESP32 GPIO assigned. The
  onboard U15 INT2 pin is unconnected.

## Charger and peripheral population

- **BQ25895 only.** U2 handles single-cell battery charging and the system
  power path. With U6 omitted, the schematic provides R3 (0 Ω) to bridge
  `VBUS` to `CHG_IN` and R16/R15 (5.1 kΩ) as the CC1/CC2 USB-C sink
  pull-downs. KiCad marks these parts DNP in the checked-in schematic. Verify
  their fit on a charger-only board.
- **BQ25895 + TPS25751D.** U2 still charges the battery. U6 handles USB-C
  Power Delivery and the power-bank path. In this build R3, R15 and R16 are
  left DNP. U6 uses the host-facing `I2Ct` bus and shares `CHG_INT` with U2.
  With the drawn ADCIN1/ADCIN2 straps and no EEPROM on `I2Cc`, the ESP32
  must load the TPS25751D configuration to enable PD operation.
  [TPS25751 datasheet, §§ 8.3.11 and 8.4.1](https://www.ti.com/lit/ds/symlink/tps25751.pdf)
- Other peripherals may be omitted, including the BME680, IMU, MQ-6/heater,
  joystick/expander and WS2812B chain. Confirm the fitted parts before
  enabling their drivers. Handle absent I²C targets and use the actual assembly
  configuration for GPIO/ADC-only peripherals.

## Shared I²C bus

SDA and SCL each have a 10 kΩ pull-up to 3.3 V (R17 and R18). Addresses below are
7-bit. Both `CHG_INT` and `JOYSTICK_INT` have 10 kΩ pull-ups to 3.3 V
(R19 and R34). When U6 is fitted, check both U2 and U6 status on a charger
interrupt.

| Device | Address | Firmware details |
| --- | --- | --- |
| BQ25895 charger (U2) | `0x6A` | GPIO5 interrupt. CE is tied low, OTG pin tied high, and charger D+/D− are open. [Datasheet](https://www.ti.com/lit/ds/symlink/bq25895.pdf) |
| TPS25751D USB-C PD controller (U6) | `0x20` | ADCIN1 tied to LDO_3V3 and ADCIN2 to LDO_1V5 select address index 1. GPIO5 interrupt is shared. [Datasheet](https://www.ti.com/lit/ds/symlink/tps25751.pdf) |
| MCP4017 digital potentiometer (U5) | `0x2F` | Wiper goes to `HV_ADJ`. R12 between the wiper and LM3478 feedback is DNP, leaving the wiper isolated from the feedback network. [Datasheet](https://ww1.microchip.com/downloads/aemDocuments/documents/MSLD/ProductDocuments/DataSheets/MCP4017-18-19-Data-Sheet-DS20002147.pdf) |
| BME680 environmental sensor (U14) | `0x76` | CSB high selects I²C and SDO is grounded. [Datasheet](https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bme680-ds001.pdf) |
| LSM6DS3 IMU (U15) | `0x6A` | CS high and SA0 grounded. INT1 goes to GPIO1. [Schematic-linked datasheet](https://www.st.com/resource/en/datasheet/lsm6ds3tr-c.pdf) |
| PCF8574 joystick expander (U19) | `0x27` | A0–A2 high. SW3 contacts pull to ground. P0 = CCW1, P1 = CCW0, P2 = push, P3 = CW0, P4 = CW1. P5–P7 are unused. Write ones to the input bits before reading. [Datasheet](https://www.ti.com/lit/ds/symlink/pcf8574.pdf) |

**Address conflict.** The BQ25895 and the onboard IMU both answer at `0x6A`
with the drawn straps. Confirm the IMU is omitted or has a hardware address
change to `0x6B` before using the bus with both devices. A bus scan alone cannot
distinguish them.

## ADC inputs and voltage dividers

The capacitors listed below connect from the ADC node to ground. Convert raw
ADC counts to calibrated pin voltage before applying the nominal multiplier.

| Measured node | GPIO / ADC channel | Source to ADC | ADC to GND | Filter | Rail voltage |
| --- | --- | --- | --- | --- | --- |
| USB `VBUS` after F1 (TP3), upstream of the optional PD power path | GPIO2 / ADC1_CH2 | R23, 4.7 kΩ | R24, 1 kΩ | C23, 100 nF | `VBUS = Vadc × 5.7` |
| VFD `VPP` (TP1), nominally 30 V | GPIO3 / ADC1_CH3 | R22, 47 kΩ | R28, 1 kΩ | C18, 100 nF | `VPP = Vadc × 48` |
| MQ-6 sense (TP7) | GPIO0 / ADC1_CH0 | Sensor resistance from `+3.3VA` to ADC | R4, value unspecified | — | `Vadc = V3.3VA × R4 / (Rsensor + R4)` |

- A 5 V VBUS gives about 0.877 V at GPIO2. At 20 V the divider would give
  about 3.51 V, beyond the ESP32-C6's specified ADC measurement range.
  Verify the fitted divider and permissible PD voltages before enabling
  higher-voltage profiles.
  [Espressif ADC characteristics](https://documentation.espressif.com/esp32-c6_datasheet_en.pdf)
- A 30 V VPP gives 0.625 V at GPIO3. The separate LM3478 feedback divider
  uses R10 (10 kΩ) plus RV4 (20 kΩ trim) above FB, and R11 (1.2 kΩ) to
  ground. With R12 DNP, RV4 sets the VPP target.
- The MQ-6 uses a variable-resistance divider. Check the fitted R4 and
  calibrate the sensor for the intended measurement. The heater uses 5 V
  through Q1, while the sensing element is excited from `+3.3VA`.

Battery voltage is available via the BQ25895's internal ADC on I²C.
Its TS input uses a fixed divider (R20 and R21, 10 kΩ each) from
`REGN` to ground. There is no battery thermistor in that circuit.
[Datasheet](https://www.ti.com/lit/ds/symlink/bq25895.pdf)

## VFD display and filament

- The TXS0104E (U10) translates the ESP32's four outputs from 3.3 V to 5 V
  for the HV5812. Shift 20 bits on rising clock edges, pulse STROBE high to
  transfer the word, and hold BLANK high to force the outputs low. OUT1 maps
  to the decimal point, OUT2–OUT8 to G, F, E, D, C, B, A respectively, and
  OUT9–OUT17 to digit grids D9 through D1. OUT18–OUT20 and DATA OUT are
  unconnected. [HV5812 datasheet](https://ww1.microchip.com/downloads/en/DeviceDoc/20005629A.pdf)
- The DRV8837 drives `HEATER_A` and `HEATER_B` from the 5 V rail. Its
  `nSLEEP` pin is tied high. Despite the `F_EN` net name, GPIO15 is IN2.
  With both inputs low the bridge is high impedance. Opposite input levels
  drive opposite polarities. [DRV8837 datasheet](https://www.ti.com/lit/ds/symlink/drv8837.pdf)
- The IV-18 filament is rated for 5 V and 85 mA nominal. Alternating
  polarity averages the voltage gradient along the cathode. Two ESP32-C6
  LEDC outputs use the same 20 kHz timer. Each drives for 48% of the period,
  with the second pulse starting half a period after the first. On a
  5.0 V rail this gives about 4.9 V RMS before bridge losses.
  [IV-18 specifications](https://rudatasheet.ru/tubes/iv18/)
  [Noritake filament drive guidance](https://www.noritake-itron.jp/eng/cs/appnote_vfd/18)
- `HV_EN` is pulled high by R6 (10 kΩ). GPIO4 low enables U16 to pull
  LM3478 FA/SD low. GPIO4 high releases FA/SD to R14's 5 V pull-up, which
  shuts down switching. [LM3478 datasheet](https://www.ti.com/lit/ds/symlink/lm3478.pdf)

Board sources are the [ESP32 sheet](../iw18-hs.kicad_sch),
[power sheet](../power.kicad_sch), [power-bank sheet](../powerbank.kicad_sch),
[peripheral sheet](../periph.kicad_sch), [VFD sheet](../vfd.kicad_sch) and
[PCB](../iw18-hs.kicad_pcb).
