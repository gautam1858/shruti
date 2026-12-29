# fw: firmware library

Event Machine programs, each tested on the ISS against a Python model of the peer device (`fw/peers.py`). The `*.contract.yaml` files are what `python -m shruti prove` checks each program against.

| Program | Words | Host setup | Peer model in the tests | Measured limit at 60 MHz |
| --- | --- | --- | --- | --- |
| `uart_tx.s` | 12 (21 SLOW) | P = bit period; `-D SLOW=1` below 916 baud (P = a quarter of the bit period) | 8N1 receiver decoding the pin trace, also at the exact nominal rate of every common baud rate from 300 to 3 Mbaud | B >= 4 |
| `uart_rx.s` | 17 (24 SLOW) | P = bit period; `-D SLOW=1` below 916 baud | 8N1 transmitter, ±3% clock error, framing errors, glitches; every common baud rate from 300 to 3 Mbaud at its exact nominal rate | B >= 9 |
| `spi_master.s` | 19 (20 BURST) | P = half SCK period; mode at assembly (`-D CPOL=1 -D CPHA=1`). One byte per select, or `-D BURST=1`: any number, with two FIFO bytes per byte sent (`fw.host.spi_burst`) | slave in each of modes 0-3, full duplex, 1 to 16 bytes per select, also with a host too slow to keep up | P >= 5 (6 MHz SCK) in every mode |
| `spi_slave.s` | 18 (CPHA 0), 15 (CPHA 1) | none (CS, SCK from the master); mode at assembly | master model in each of modes 0-3; EM0 master paired with EM1 slave in each mode | Proved: SCK phase >= 4; CS to first SCK edge >= 5 (CPHA 0) or >= 3 (CPHA 1); CS high >= 9 between selects |
| `i2c_master.s` (writes only) | 32 | P = SCL low time; speed grade at assembly (`-D FAST=1`: SCL high for P/2); CFG = MSB-first, 8 bits | slave with ACK/NACK and clock stretching | 100.0 kHz at P = 299; 400.0 kHz at P = 99 with FAST = 1 (P >= 78 for fast-mode tLOW) |
| `i2c_master_rw.s` | 19 | P = SCL low time; `-D FAST=1` as above. The host sends bus steps, 2 bits each (`fw.host.i2c_encode`), and decodes the answer (`i2c_decode`): writes, reads, repeated STARTs, any length | target with registers, NACKs and clock stretching; random transactions | 99.7 kHz at P = 300; 394.7 kHz at P = 100 with FAST = 1 (P >= 78 for fast-mode tLOW) |
| `i2c_target.s` | 32 | none; the host answers each received byte, address included, with 0x00 (ACK) or 0xFF (NACK), and SCL is stretched until it does | stretching-aware master model with any data hold time, NACKs and repeated STARTs; EM0 master paired with EM1 target at 100 and 400 kHz | Proved for SCL high >= 4 cycles, low >= 11 (about 4 MHz), and START hold and STOP setup >= 3; writes only, reads with `i2c_target_read.s` |
| `ws2812.s` | 13 (12 OLD) | P = 19 for current parts, or `-D OLD=1` and P = 24 for original ones; the two have limits no single waveform meets | LED input that checks every pulse against the datasheet | P >= 6 proved |
| `dshot.s` | 17 | P = bit time: 100 for DShot600, 200 for DShot300; one 16-bit word per frame (`fw.host.dshot_frame`) | speed controller that checks pulse widths, bit time and checksum | P >= 16 proved |
| `wiegand.s` | 15 | P = pulse width, 3,000 for 50 us; two 13-bit words per card (`fw.host.wiegand26`) | door controller that checks pulses, gaps and both parity bits | P >= 4 proved |
| `ps2_device.s` | 22 | P = half the clock period, 2,400 for 40 us; one 11-bit word per frame (`fw.host.ps2_frame`), one frame at a time. SYNC flag 0: sent; flag 1: the PC took the clock, send it again | PC that takes the clock at any moment, or after every byte | P >= 24 proved |
| `onewire.s` | 18 (18 BITS=1, 19 RESET) | P = 360 (6 us); send 0xFF to read. `-D RESET=1` gives resets and `-D BITS=1` single slots, for Search ROM (`fw.host.onewire_search`): on the other engine and the same pin, or on the same engine, reloaded by the host | DS18B20 at both ends of its timing ranges, 1 to 7 of them on one wire, and an empty bus | P >= 30 proved |
| `i2c_target_read.s` | 23 | engine 1, with `i2c_target.s` on engine 0 of the same pins; the steps are in the file | I2C master reading registers after a repeated START, quick and slow hosts | Proved for SCL high >= 4 cycles, low >= 12 |
| `glitch.s` | 6 | P = delay from the line's next falling edge; any byte arms one low pulse of `WIDTH` cycles (8) on a line the other engine is using. For fault demos: no contract, so `shruti load` refuses it | Watch on the RTL (`test/test_protocols.py`) | not measured |

## Pins

Every program defaults to Tiny Tapeout's recommended Pmod pinout (https://tinytapeout.com/specs/pinouts/) on the `uio` header, so a standard UART, SPI or I2C Pmod plugs straight in. The top row is the default; `-D ROW=1` (or `fw.load(name, ROW=1)`) moves a program to the bottom row, so two programs can run at once, one per EM. Bus pin Bn is `uio[n]`.

| Protocol | Top row (default) | Bottom row (`ROW=1`) |
| --- | --- | --- |
| UART (`uart_tx`, `uart_rx`) | TXD B1, RXD B2 | TXD B5, RXD B6 |
| SPI (`spi_master`, `spi_slave`) | CS B0, MOSI B1, MISO B2, SCK B3 | CS B4, MOSI B5, MISO B6, SCK B7 |
| I2C (`i2c_master`, `i2c_master_rw`, `i2c_target`, `i2c_target_read`) | SCL B2, SDA B3 | SCL B6, SDA B7 |
| WS2812 (`ws2812`), DShot (`dshot`) | data B1 | data B5 |
| Wiegand (`wiegand`) | D0 B0, D1 B1 | D0 B4, D1 B5 |
| PS/2 (`ps2_device`) | CLK B2, DATA B3 | CLK B6, DATA B7 |
| 1-Wire (`onewire`) | B0 | B4 |

The demo board's microcontroller can emulate an SPI RAM on the SPI top row. Any other pin is a one-line change to the program's `.pin` directives.

```python
import fw
words = fw.load("uart_tx")        # assembles fw/uart_tx.s
words = fw.load("spi_master", CPOL=1, CPHA=1, ROW=1)   # mode 3, bottom Pmod row
```

Tests: `python -m pytest fw`.
