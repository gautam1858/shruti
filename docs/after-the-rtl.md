# Protocols written after the hardware was finished

The Verilog in `src/` has not changed since commit 733f9ab. Everything on this page was written after that commit, as firmware only, so it shows what the finished chip can be taught rather than what it was designed for. To check: `git diff 733f9ab HEAD -- 'src/*.v' isa/` prints nothing. (The clock moved from 50 to 60 MHz on 28 Dec: that is a setting in `src/config.json` and `info.yaml`, not in the Verilog.)

| Protocol | Program | Words of 32 | Proved, for any number of frames | Device model that checks it | On the RTL |
| --- | --- | --- | --- | --- | --- |
| WS2812 LEDs | `ws2812.s` | 13, or 12 for original parts | P = 6..4,000 | LED holding every pulse to the datasheet of its generation | yes |
| DShot motor commands | `dshot.s` | 17 | P = 16..8,000 | speed controller: pulse widths, bit time, checksum | yes, DShot600 at full speed |
| Wiegand card reader | `wiegand.s` | 15 | P = 4..65,535 | door controller: pulse and gap limits, both parity bits | yes, time scaled |
| PS/2 keyboard or mouse | `ps2_device.s` | 22 | P = 24..65,535, while the PC leaves the clock alone | PC: clock and data limits, and taking the clock at any moment | yes, time scaled |
| 1-Wire master, with Search ROM | `onewire.s` | 18 for bytes, 18 for single bits, 19 for resets: on both engines, or on one that the host reloads | P = 30..65,535; resets P = 6..49,000 | DS18B20 thermometer at both ends of its own timing ranges | yes, time scaled |
| I2C target that can be read | `i2c_target_read.s` beside `i2c_target.s` | 23 and 32, one engine each | any master with SCL high for 4 cycles and low for 12; P is not used | I2C master reading registers after a repeated START | yes |

"Time scaled" means that P and the device model's clock are both smaller by the same factor (10 for 1-Wire and PS/2, 125 for Wiegand), so the simulation ends in seconds; all ratios and limits are the real ones. Nothing here has run on a real device yet. The right P for a given core clock comes from the same limits: `python -m shruti solve fw/ws2812.s --mhz 60`.

The timing limits come from the WS2812B and DS18B20 datasheets. DShot has no published tolerance, so its model allows 5% of a bit time around the nominal widths. The Wiegand limits are those that card-reader documents quote from SIA AC-01, and the PS/2 limits are the commonly published ones; neither was checked against the original standard.

## What they show about the instruction set

- **`OUT pin, OSR @T+d` is most of a pulse-width protocol.** WS2812 and DShot differ only in the steps between three edges.
- **`~OSR` makes a two-wire protocol cheap.** One data bit goes out on one line and its complement on the other, so Wiegand needs no branch per bit.
- **Two engines can share a line by taking turns.** 1-Wire resets and I2C target reads both need more than 32 words, and each fits as a second program on the same pins.
- **32 words is the size of a step, not of a protocol.** The host can change an engine's program while the bus is idle and the other engine carries on. One engine runs a whole 1-Wire master, 55 words in three programs, finds every thermometer on the wire and reads each, while the other sends the results over UART (`docs/host-interface.md`, "Changing the program"). It works where the bus lets the master pause, as 1-Wire does between slots; it would not work inside a frame.
- **An engine can also be the fault.** `glitch.s`, 6 words, puts one short pulse into the other engine's traffic, and Watch catches it.

- **The Ear can learn a bus it was not built for.** `python -m shruti teach` retrained it on recordings of `ws2812.s`, and the finished RTL then names WS2812 on its class pins, confidently, while one of its own engines sends it (`ear/README.md`).

## What does not fit, and why

| Protocol | Reason |
| --- | --- |
| Full-speed USB, 12 Mbit/s | 5 cycles per bit at 60 MHz. The UART receiver needs 9, and bit stuffing and CRC would come on top |
| 10BASE-T Ethernet, 10 Mbit/s | 3 cycles per half bit: about one instruction per edge once data is fetched. It needs a hardware serializer |

Not written: commands from the PC to a PS/2 device, DShot telemetry replies, SWD and infrared remotes.
