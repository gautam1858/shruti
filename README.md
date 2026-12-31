![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/formal/badge.svg)

# Shruti: a protocol emulator that listens before it speaks

Shruti (Sanskrit: "that which is heard") is an open-source protocol emulator chip for Tiny Tapeout (IHP 130 nm CMOS5L, 8x4 tiles, 60 MHz), built for the [Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/). Clip it to a bus you do not know and it drives nothing. A small neural network on the chip names the bus from the timing of its edges. The host then loads firmware for that bus, and it loads only firmware whose timing a solver has proved.

![Block diagram](docs/block-diagram.png)

- **It speaks.** Two small engines run UART, SPI and I2C in both roles, at the standard settings, from 32-word programs. Every timed action is an offset from the hardware timestamp of the last edge, so it lands on the same cycle whatever path the program took.
- **It listens.** The Ear, a ternary network of 1,344 bits, names one of 8 buses and says whether it is sure. Its weights are loaded by the host, so it can learn another bus after fabrication.
- **It checks.** Watch triggers when a rule on the bus is broken and keeps the last 16 events with their timestamps.
- **It can be taught.** Ten protocols were written after the hardware was finished, as text files of at most 32 instructions. WS2812, DShot, Wiegand, PS/2, 1-Wire, JTAG, SWD and RC-5 remotes have a contract and a proof. CAN and low-speed USB are tested but not proved. All run on the RTL, and every bus the Ear can name now has firmware.

**Try a protocol of your own:** [one page, no RTL, only Python](docs/new-protocol.md). **Read next:** [the write-up](docs/writeup.md) (how it works, what was found, what does not work), the [instruction set](isa/isa.yaml), the [host interface](docs/host-interface.md), the [verification log](docs/verification-log.md).

## Check it yourself

```
git clone https://github.com/gautam1858/shruti && cd shruti
pip install -r requirements.txt -r test/requirements.txt     # Python 3.11; Icarus Verilog for the RTL step
make judge PYTHON=python                                     # 5 minutes: proofs, a refused program, protocol tests
```

## What is shown, and how

No silicon, no board and no real device on a wire yet. The Ear and three of the receiving programs have been tried on recordings that others made of real devices.

| Claim | Models | Proof | RTL | Routed netlist | sigrok decodes it | FPGA board, real device |
| --- | --- | --- | --- | --- | --- | --- |
| UART, SPI (modes 0-3), I2C (100 and 400 kHz), both roles | yes | yes | yes | part | yes | no |
| WS2812, 1-Wire, PS/2, Wiegand | yes | yes | yes | part | yes | no |
| DShot | yes | yes | yes | part | no decoder | no |
| JTAG at 5 MHz, SWD at 2.5 MHz, RC-5 | yes | yes | yes | yes | yes | no |
| CAN node: receives, sends, gives way (125 kbit/s to 1 Mbit/s; on the RTL 125 and 250) | yes, and 442 recorded frames | no | yes | yes | yes | no |
| Low-speed USB device: a mouse that a PC enumerates | yes, and 6,317 recorded packets | no | yes | yes | yes | no |
| Manchester receiver | yes, and recordings of a remote, ten RFID cards and a DALI bus | no | yes | yes | | no |
| Engines match the reference in every register, every cycle | random programs | 27 properties | yes | part | | no |
| The Ear matches its reference bit for bit | | arithmetic units | yes | part | | no |
| The Ear names buses | simulated buses, 225 recordings of 44 real devices | | yes, two of the recordings too | | | no |
| Watch records and triggers as specified | yes | | yes | part | | no |
| Listen, load proved firmware, answer an I2C master | | | yes, with a model as the master | | | no |
| 60 MHz, 0 DRC, antenna and LVS errors, precheck | | | | yes | | |

"Part": the netlist is simulated with fewer or shorter cases, because it is slow. Proofs have limits of their own ([write-up, section 5](docs/writeup.md#5-speaking-safely)).

## The numbers

| | |
| --- | --- |
| Area | 719,491 um2 of cells, 59.6% of 8x4 tiles, flip-flops only |
| Clock | 60 MHz, setup slack +1.96 ns at the slow corner, +7.39 typical (commit a19f722) |
| Host link | SPI mode 0, up to 7.5 MHz |
| The Ear on real devices it was not trained on (recordings, `ear/REPORT.md`) | I2C right on 94% of windows (12 devices), UART 67% (11), SPI 27% (6), low-speed USB 97% (2) |
| The Ear on simulated buses, held out | 84.8% right; 98.7% of confident answers right; confident on 27% |
| Listening before speaking, on 225 recordings of 44 devices | wrong name 3 times; "I2C", the one bus the demo answers on, never said of the 32 devices that are not I2C, and said of 4 of the 12 that are |
| Program sizes, of 32 words | UART 12 and 17, SPI 19 and 18, I2C 19 and 32 (+23 for reads), WS2812 13, DShot 17, Wiegand 15, PS/2 22, 1-Wire 18, JTAG 16, SWD 26, RC-5 12, Manchester 11, CAN 32 and 23, USB 23 and 32 |

## Known limitations

- **No real device has been on the other end of a wire,** for any protocol, and the FPGA build has not run on a board.
- **The Ear is good at I2C and low-speed USB, fair at UART, and poor at SPI, CAN and Manchester** on recordings of real devices. Half of the SPI windows are called JTAG. CAN, PS/2, JTAG and Manchester have one held-out device each, too few to judge; the PS/2 keyboard is called SPI and the Manchester one, a DALI bus, UART.
- **It is cautious.** On real I2C 20% of windows are confident, on real UART 13%, so a host may listen for a while. On simulated buses UART is confident on 0 to 2% of windows and CAN on none. The class pins show confident answers only, so do not wait there for CAN.
- **A bus that is none of the eight can still be named confidently.** Full-speed USB is called low-speed USB. The out-of-distribution flag does not catch this reliably, so "confident" means "of these eight buses, this one".
- **CAN is named only near the bit rates in its training,** 125, 250, 500 and 1,000 kbit/s; at others the Ear mostly says UART.
- **Weights belong to one core clock.** Another clock needs `shruti train --mhz`.
- **One stray pulse can spoil a window,** because times are measured against the shortest one in it.
- **What the proofs leave out:** the RTL is tied to the instruction set by tests and properties, not by one proof; the two halves of the I2C target are proved apart; the UART receiver, the SPI master and the write-only I2C master are proved for two bytes from reset, all other proofs hold for any number; the PS/2 device is proved while the PC leaves the clock alone; the CAN, USB and Manchester programs are not proved at all.
- **CAN and USB share a deadline with the host,** and the SPI link decides. The chip can acknowledge CAN frames at 125 kbit/s; at higher rates another node must. USB answers start 6.3 bit times after a packet with a host that needs 0.5 us to check it; the limit is 6.5.
- **Not built:** Ethernet and full-speed USB, which are too fast for the engines. The [write-up](docs/writeup.md#6-flexibility-after-the-hardware-was-finished) has the arithmetic.
- **Watch is at half its planned size:** 2 monitors and 16 entries. The full size would pass 65% utilisation.

## Repository layout

| Path | Contents |
| --- | --- |
| `docs/` | Write-up, how to add a protocol, architecture spec, host interface, verification log, datasheet text (`info.md`) |
| `isa/` | The instruction set as data: `isa.yaml` is the single source of truth |
| `src/`, `test/` | The Verilog and its cocotb tests (what the GDS and test actions build) |
| `iss/`, `asm/` | Cycle-accurate instruction set simulator; assembler and disassembler |
| `fw/` | Firmware library with contracts, models of the devices at the other end and host-side encoders |
| `shruti/` | The command line: `python -m shruti run`, `prove`, `solve`, `load`, `teach`, `judge` |
| `prove/` | Contracts and the Z3-based prover |
| `ear/` | The Ear: definition, reference model, training, recordings of real devices, evaluation |
| `watch/` | Watch: definition and reference model |
| `host/` | MicroPython software for the microcontroller next to the chip, and the listen-then-answer demo |
| `verify/` | Formal properties, planted-bug runs, the signoff gate |
| `synth/` | Early synthesis estimates with Yosys |
| `fpga/` | Tang Nano 20K build at 60 MHz (61% of LUTs, 68 MHz estimated); not yet run on a board |

## Build and test

```
python -m pytest                 # simulator, assembler, firmware, prover, Ear, host software
cd test && make                  # the RTL, with Icarus Verilog and cocotb
cd test && make GATES=yes        # the netlist, after the GDS action has run
cd verify && sby -f em.sby prove # formal properties (needs SymbiYosys)
python -m ear.evaluate --write   # the Ear's evaluation in ear/REPORT.md (about 20 min)
```

GitHub Actions run the tests, the formal properties, the flow to GDS with a signoff check, the precheck, the FPGA build and the datasheet on every push. The sigrok checks are part of the tests there; only the netlist job skips them, as it has no `sigrok-cli`.

Licence: Apache-2.0. The recordings in `ear/real.npz` are windows cut from the sigrok project's example captures (`ear/real.yaml` names each file).
