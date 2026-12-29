# fpga: Tang Nano 20K prototype

`tangnano20k/` builds Shruti for a Sipeed Tang Nano 20K (Gowin GW2AR-18C) with the open toolchain: Yosys `synth_gowin`, nextpnr-himbaechel and Apicula's `gowin_pack`. The RTL is `src/` unchanged; `tangnano20k/top.v` adds only the pad buffers, a reset synchroniser on button S1 and the LED inversion.

```
sh fpga/tangnano20k/build.sh        # from the repo root; writes fpga/tangnano20k/out/shruti.fs
```

The `fpga` workflow builds it on every push and keeps the bitstream and the logs.

The core runs at the ASIC's 60 MHz, which a PLL makes from the board's 27 MHz oscillator, so programs, bit periods (P) and the Ear's weights are the same as the chip's. The chip stays in reset until the PLL has locked.

Measured (RTL of commit e778b41, 29 Dec 2026):

| Resource | Used | Of |
| --- | --- | --- |
| LUT4 | 12,700 (61%) | 20,736 |
| Flip-flops | 3,893 (25%) | 15,552 |
| ALU | 3,488 (22%) | 15,552 |
| I/O | 19 | 384 |
| Block RAM | 0 | 46 |
| PLL | 1 | 2 |

nextpnr's estimate after routing is 68.0 MHz against the 60 MHz it was asked for, and the build fails if a later one falls short. The estimate moves by several MHz from one run to the next: the same RTL constrained to 27 MHz gave 70.1 MHz in November and 58.1 MHz in December. Open Gowin timing data is not signoff; if a board misbehaves at 60 MHz, slow the clock first.

## Pins

| Signal | Pin | From |
| --- | --- | --- |
| 27 MHz clock | 4 | Sipeed's examples |
| Reset (button S1, pressed = reset) | 88 | Sipeed's examples |
| LEDs, active low: IRQ, Ear confident, Ear class (3), Ear OOD | 15-20 | Sipeed's examples |
| B1 (Pmod UART TXD) to the on-board USB-UART | 69 | Sipeed's examples |
| Host SPI SCK, MOSI, CS_n, MISO | 52, 53, 71, 72 | pins Sipeed's examples bring out to a joystick adapter |
| B0-B7 | 27-34 | pins Sipeed's examples bring out to the RGB LCD connector |
| M0-M3, trigger-in, trigger-out | 35-38, 39, 40 | the same |

The first four rows are the pins Sipeed's examples (github.com/sipeed/TangNano-20K-example) use for those parts. The others are pins those examples bring out to external parts; check them against the board schematic before wiring anything to them.

## Not done yet

- Nothing has run on a board: there is a bitstream and a timing estimate, not a measurement. Nothing about real devices is claimed until hardware runs.
- The PLL settings are Apicula's own (`gowin_pll`), not checked on a board.
- The host is a Raspberry Pi Pico with the MicroPython files in `host/`, wired to the four host SPI pins. That software has only driven the RTL in simulation (`test/test_host.py`).
- The tests against a USB-UART adapter, an SPI flash and an I2C sensor (spec milestone, FPGA bring-up 6 Dec 2026).
