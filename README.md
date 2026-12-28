![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/formal/badge.svg)

# Shruti: an event-native protocol emulator ASIC that also listens

Shruti (Sanskrit: "that which is heard") is an open-source protocol emulator chip for Tiny Tapeout (IHP 130nm CMOS5L, 8x4 tiles), built for the [Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/). It speaks UART, SPI and I2C from firmware, and it listens: an on-die ternary classifier names a bus it was trained on from its edge timing, says when it is confident, and can be retrained after fabrication.

**Target** Tiny Tapeout 8x4, IHP 130nm CMOS5L · **Clock** 60 MHz · **Logic** 37,247 cells synthesised, 59.6% placed utilisation at 8x4, timing met at 60 MHz with +2.0 ns at the slow corner (commit a19f722), flip-flops only · **Submission** 12 Jan 2027 for the 18 Jan deadline · **Licence** Apache-2.0

Full design: [docs/architecture-spec.md](docs/architecture-spec.md).

![Block diagram](docs/block-diagram.png)

## One idea

A single hardware stream of filtered, timestamped pin edges (16.7 ns resolution) fans out to three consumers: Event Machines (firmware that speaks), Watch (rule monitors and a flight recorder that check), and the Ear (a learned model that identifies). Only the scheduler drives pins; only the host loads programs and weights.

## What we do differently from PIO

The RP2040's PIO is cycle-exact, but its timing is relative to its own instruction stream: a response to an input edge lands however many instructions later the program takes to react, and that varies with the code path. Shruti anchors every timing-critical instruction to T, the hardware timestamp of the last matched edge, so a response lands at T+d whatever the path. The idea is not new: NXP's eTPU has channel time latches, XMOS's xCORE has timed ports, and FlexPRET has timing instructions. Three instructions PIO has no equivalent for:

1. `WAIT pin, edge, timeout`: blocks until the edge or a hardware timeout counted from T. Needed for CAN arbitration, I2C clock stretching and USB turnaround.
2. `IN pin @ T+d`: hardware samples the pin at a computed future time, so a mid-bit read is one instruction.
3. Edge-latched snapshot: all 12 watchable pins are latched as they stood at the matched edge, so a slave reads data at the clock edge, not several cycles later.

Two Event Machines, 16-bit instructions, 32 words each. Program sizes in words: UART transmit 12, UART receive 17, SPI master 19 (20 for multi-byte bursts), SPI slave 18 (15 with CPHA = 1), I2C master 19 for any mix of writes and reads with the host supplying the bus steps, or 32 for a write-only master that frames each transaction itself, I2C target 32 (writes; 23 more on the other engine for reads), and, written after the hardware was finished, WS2812 LEDs 13, DShot 17, Wiegand 15, PS/2 device 22 and 1-Wire 18 (`docs/after-the-rtl.md`). A protocol can be longer than one program: the host can change an engine's program between transactions while the other engine carries on, and one engine runs a 1-Wire master of 55 words in three proved programs that way.

## The Ear: identify, abstain, learn

Hardware compresses a 256-edge window into 72 features: log2-domain interval ratios normalised to the shortest interval seen, which do not depend on speed, each pin's shortest and longest interval, which do, and pair timing between pins, with the pins sorted by activity so the wiring does not matter; a 9600-baud UART and a 1-Mbaud UART produce the same interval histogram. (That holds for the features; at 9,600 baud a 1.1 ms window holds only about 5 edges, so today the activity gate flags almost every window. See Known limitations.) A host-loaded ternary MLP (640 weights and 8 thresholds, 1,344 bits, 648 cycles per inference) reports a class on three LED pins, a confidence flag and an out-of-distribution flag. It identifies the protocols it was trained on and sets a confident flag when it is sure: on held-out simulated buses the class is right 99.6% of the time the flag is set (`ear/REPORT.md`). Flagging traffic it was never trained on does not work yet (Known limitations). New protocols are learned without a re-spin: `shruti teach` takes logic-analyser recordings of a bus, retrains the ternary network with it in the place of one class, tests it on recordings kept out of training, and writes the SPI writes that load it. Taught WS2812 from 13 recordings of our own LED firmware on the simulator, it then named every one of 3,650 windows of new frames, 77% of them confidently; the shipped weights, which have no such class, call it CAN or Manchester. Weights belong to one core clock: moving the design to 60 MHz meant retraining (`ear/README.md`). The taught weights are in `ear/weights/ws2812.*` and run on the RTL and the routed netlist. It has not been given a recording of a real device yet, and reading the features out of the chip itself waits for a board. The per-pin shortest-interval code doubles as a bus-speed estimate with no ML at all.

## Watch: a protocol trigger with a flight recorder

**Built at the cut level** (`src/shruti_watch.v`, `watch/SPEC.md`): 2 rule monitors and a 16-entry recorder, 73,965 um2 at 50 MHz. The full size (4 monitors, 32 entries) would leave too little room under the 65% utilisation ceiling, so it is not planned.

Each host-configured rule monitor matches an edge on one pin, a guard over the 12-pin snapshot and bounds on the interval since that pin's last edge, for example "a UART pulse shorter than half a bit" or "an edge on MOSI while SCK is high". A match counts, can trigger, and can set a SYNC flag for the Event Machines. A rule, the Ear's unknown flag rising, a change of the Ear's class pins, a trigger-in edge or the host triggers the recorder: it keeps up to 15 more entries and freezes, raises IRQ and drives trigger-out for a scope. Each entry is a timestamp and the levels of all 12 pins, so edges on several pins in the same cycle are kept together. Rules catch the violation you can name; the Ear is meant to catch the traffic you cannot, though its unknown flag does not do that reliably yet (Known limitations). Watch observes only; nothing in Shruti alters the bus.

## Proved firmware

Every protocol program is meant to ship with a machine-checked proof that it meets its timing contract; today every one in `fw/` has one: UART transmit and receive, the SPI master and slave, both I2C masters, both halves of the I2C target, WS2812, DShot, Wiegand, the PS/2 device (while the PC leaves the clock alone) and the 1-Wire master. The SPI slave's proof says what a listener must get right: it answers a select completely or stays off the line for all of it, whatever the timing of the master's edges and of the host's reply. `shruti prove` symbolically executes the ISS over the program with the data bytes and the bit period left symbolic and hands the arithmetic to Z3; a proof or a counterexample trace comes back in seconds, and `shruti load` turns a program into the host's SPI writes only if exactly those words are proved and P is in the proved range (it does not talk to a board yet). `shruti solve` finds that P from the device's datasheet limits and the core clock, or names the limits that clash. The RTL is tied to the ISS by cycle-exact differential testing and by 27 SymbiYosys properties of the Event Machine; a bounded formal equivalence check against a transliteration of the ISS is planned. The aim is that firmware for a protocol the chip was not designed for is accepted or rejected by the prover, not by review. The WS2812 driver is the first such program: written after the RTL was finished, it is proved for any number of bytes and runs on the RTL. The idea goes back to proof-carrying code (Necula and Lee, 1996), with one difference: no proof travels with the firmware, the host runs the prover itself, so the prover is part of what has to be trusted.

## Stretch: 10 Mbit Ethernet

Not built. The Event Machines cannot issue an instruction per half-bit at 10 Mbit/s, so Ethernet transmit is a ~150-cell hardware Manchester serializer fed from the OSR, with the host supplying preamble and CRC32. A link pulse every 16 ms lights a switch's LED; one ARP or ICMP frame shows up in tcpdump on a laptop. Receive is a further stretch on DDR edge capture (10 ns timestamps, fully synchronous). Ethernet needs whole-cycle bit periods, which the 60 MHz core gives: 6 cycles per bit.

## Silicon realities

- I/O: all 24 Tiny Tapeout signals. 8 bidirectional bus pins (`uio`) with per-pin open-drain mode for I2C and 1-Wire (CAN goes through an external transceiver), 4 input-only monitor pins, a 3-wire host SPI, trigger-in, and outputs for MISO, IRQ, trigger-out, the class LEDs and the two flags. The demo board's RP2040 is the host.
- Memory first: all state in flip-flops. Measured at commit fcafc0b: 4,396 flip-flops and 27,789 cells synthesised for the Event Machines, program memory, input path, host SPI and the Ear; 619,342 um2 of cells, 68.6% of the 6x4 core after placement, with 50 MHz met at all corners. At 8x4, commit f45ddf0 (with the prescaler and class pins, and synthesis set back to the area strategy the 6x4 runs used): 32,802 cells, 620,146 um2, 51.3% of the core, +5.2 ns of setup slack at the slow corner. Watch has to fit in the rest. IHP SRAM macros are allowed and can be powered on Metal4 (spec section 8); putting the Ear's weights and Watch's recorder in macros is planned and will be measured on a GDS run.
- Glitch filter: per pin, fully synchronous, configurable (bypass, 2-of-3 or 3-of-5 majority). 3-of-5 rejects pulses under 50 ns at 60 MHz and suits buses up to a few MHz; faster clocks use 2-of-3 or bypass. No analog delay lines: nothing to calibrate, and it can be formally checked.

## Verification

What runs on every push:
- a formal proof in SymbiYosys that the Ear's multiply-accumulate, requantisation, argmax and decision units compute what the specification says for every weight and feature value (`verify/ear.sby`); the schedule that feeds them is checked bit-exact in simulation, not formally;
- a cycle-accurate Python ISS written before any RTL, and cycle-exact differential testing of the RTL against it on random programs;
- 27 SymbiYosys properties of the Event Machine, proved by k-induction: an armed slot fires at exactly T+d, never earlier, never twice; LATE as the ISA defines it; WAIT timeouts; no silent FIFO overflow or underflow; PC and HALT. Each one fails on at least one of 31 planted bugs (`verify/README.md`);
- bit-exact checks of the Ear's RTL against its Python reference, window by window;
- mutation tests of the RTL test suite and of the formal properties, counted apart from real bugs (`docs/verification-log.md`);
- gate-level simulation of the routed netlist, and a signoff gate on post-route timing, DRC and antenna metrics.

- every firmware program on the RTL, against live bus models or against its counterpart on the other engine: an I2C target that stretches the clock, an SPI slave in every mode, a WS2812 input that checks the datasheet's limits, UART and SPI with both ends on the chip (`test/test.py`), a DS18B20, a PS/2 host, a Wiegand and a DShot input and an I2C master reading registers (`test/test_protocols.py`);
- a fault demo on the RTL: one engine puts a 133 ns pulse into the other's UART byte, and Watch triggers on it and records its width (`test/test_protocols.py`).

Planned: formal properties for edge capture (no edge lost while an EM waits) and the flight recorder, and an FPGA prototype (Tang Nano 20K) run against a USB-UART adapter, an SPI flash and an I2C sensor.

## Status

Spec v1.0: 23 Sep 2026, with the ISA reconciled to v1.1 (`docs/isa-decisions.md`). RTL in Verilog.

### Built and tested (as of 27 Dec 2026)

Every line names its evidence; the GitHub Actions in `.github/workflows` run all of it on every push.
- **Event Machines** (two), the 24-bit timestamp counter, the 12-pin input path with its glitch filter, the pin drivers and the host SPI (`src/`, `docs/host-interface.md`). They match the ISS in every register, FIFO and pin, every cycle, over 60 random two-EM programs with random pins and host traffic (`test/test.py`: `event_machines_match_the_iss`), plus directed FIFO corner tests (`tx_fifo_write_in_the_cycle_of_a_pull`, `rx_fifo_two_byte_push_wraps`, `rx_fifo_read_in_the_cycle_after_a_push`) and the input path against its reference (`input_path_matches_reference_model`, `glitch_filter_modes`).
- **27 formal properties of the Event Machine**, proved by k-induction, each failed by at least one of 31 planted bugs (`verify/README.md`, `formal` workflow).
- **The classifier proof:** the Ear's multiply-accumulate, requantisation, argmax and decision units, proved against the specification for every input (the dot products by k-induction on the running sum); each of 10 planted bugs fails (`verify/ear.sby`). The 648-cycle schedule that feeds them is checked bit-exact in cocotb, not formally.
- **UART out of a pin:** `fw/uart_tx.s`, loaded and started over SPI, sends bytes out of B1 (the Pmod UART TXD pin), checked against the ISS (`uart_tx_out_of_a_pin`).
- **The Ear in RTL:** 72 features, canonical pin order, a ternary 72-8-8 MLP, the weight ring and HOLD-mode readback; a timebase prescaler of 1, 4, 16 or 64 cycles per tick (`EAR_CFG`) so slow buses fill their windows, and class pins that hold the last confident answer. Bit-exact to `ear/features.py` and `ear/mlp.py` in class, flags and their timing on every window, and in all 72 features read back over SPI (`test/test.py`, the tests starting `ear_`).
- **Watch at the cut level:** 2 rule monitors, the trigger and a 16-entry recorder, cycle-exact to `watch/model.py`. Checked every cycle (trigger-out and IRQ) and then register by register, SYNC flag by flag and byte by byte of the recorder, on random monitors, sources and edges across all 12 pins and trigger-in, on the Ear's OOD and class-pin sources with the trained weights, and on the host trigger, freeze and re-arm (`test/test.py`, the tests starting `watch_`), with hand-counted rules besides. 15 planted bugs, each caught; the random co-simulation alone missed five, which the directed tests were written for (`docs/verification-log.md`).
- **Gate level:** the cocotb tests on the routed netlist, 26 passing and 4 RTL-only skipped in the build of commit 7ebeedf (`gl_test` job). The tests added after that commit run in the same job of later builds.
- **Physical, 8x4, with Watch:** 60 MHz met at all three corners, setup slack +1.96 ns at the slow one, +7.39 at typical and +9.83 at fast, worst hold slack +0.10 ns, 59.6% utilisation (719,491 um2 of cells), 0 DRC, 0 antenna and 0 LVS errors (commit a19f722, built on 27 Dec with LibreLane 3.1.0). At 50 MHz the same Verilog had +5.19 ns at the slow corner (commit 733f9ab), so a slower clock is always open to a host, with the Ear's weights retrained for it; Watch at the cut level costs 73,965 um2. The `signoff` job fails the build on negative slack, DRC, antenna, LVS, illegal-overlap or unmapped-cell errors, and warns on slew, cap and fanout (`verify/signoff.py`).
- **ISS** (`iss/`), generated from `isa/isa.yaml`: every instruction and scheduler rule (`iss/tests`).
- **Assembler and disassembler** (`asm/`): round trip over all 65,536 words; conditional assembly and `-D` overrides, so one source builds every SPI mode.
- **Firmware** (`fw/`), on Tiny Tapeout's recommended Pmod pinouts (either row): UART transmit and receive at every common baud rate from 300 to 3 Mbaud, SPI master and slave in each of modes 0-3, the master with one byte or any number of bytes per select, an I2C master at 100 and 400 kHz that writes, reads and issues repeated STARTs, an I2C target that receives writes (the host answers each ACK), and WS2812 LEDs in both of the part's datasheet timings, each tested on the ISS against a model of the peer device, with injected faults (`fw/tests`). Controller and target roles both exist for SPI and I2C, and two protocols run at once, one per EM and Pmod row (`test_two_protocols_at_once`).
- **Firmware on the RTL with live peers:** register reads from an I2C target that stretches the clock, a flash ID read over SPI in all four modes, and a WS2812 frame within the datasheet's limits, with the host feeding the FIFOs over the chip's own SPI port; and both ends of a UART and an SPI link on the two engines, joined by wires outside the chip (`test/test.py`).
- **Protocols written after the RTL was finished** (`docs/after-the-rtl.md`): WS2812, DShot, Wiegand, a PS/2 device, a 1-Wire master that finds and reads several thermometers on one wire, and reads from the I2C target, on the ISS and the RTL against device models. None has met a real device yet.
- **Proofs** (`prove/`, `python -m shruti prove`): UART transmit, WS2812, DShot, Wiegand, the PS/2 device (while the PC leaves the clock alone) and the 1-Wire master (any number of frames), UART receive, SPI master (each of modes 0-3, single bytes and every grouping of bytes into selects), the write-only I2C master, the read/write I2C master for any number of bus steps in any order (standard and fast builds), the SPI slave in each mode, and the I2C target receiving and sending any number of bytes in any number of transactions, against their contracts, with counterexamples replayed on the ISS and drawn as waveforms.
- **Ear training and evaluation** (`ear/`): the bit-exact reference, the protocol simulator, a trained model (94.8% test accuracy on simulated buses at 60 MHz and the prescaler a host would pick, UART recall 80%; with per-class margins, confident on 57% of windows and right on 99.6% of those) and its evaluation in `ear/REPORT.md` (coverage by speed, foreign signals, held-out classes, float against integer; `ear/evaluate.py`).

### Planned

The spec's milestone dates for these have passed (`docs/architecture-spec.md`, "Milestones to the deadline"):
- Watch at full size (4 monitors, a 32-entry recorder): not planned. The cut level took 73,965 um2 and 6.1 points of utilisation; doubling it would pass the 65% ceiling.
- FPGA bring-up on a Tang Nano 20K against a USB-UART adapter, an SPI flash and an I2C sensor. The bitstream builds (60% of LUTs, 70 MHz estimated, `fpga/README.md`); nothing has run on a board yet.
- Formal properties for edge capture and the recorder; a bounded equivalence check of the Event Machine against an ISS transliteration.
- Confident answers for CAN, UART and SPI on most of their windows, and CAN at every bit rate: by training on recordings of real buses. The hardware does not change.
- a link from `shruti load` and `shruti teach` to a real board, teaching from real recordings, and more protocols the chip was not designed for.
- Low-speed USB and the Ethernet stretch: not started.

### Known limitations

On simulated buses with the shipped weights (`ear/REPORT.md`), each bus at the prescaler a host would pick:
- **CAN, UART and SPI are rarely confident.** Each class has its own margin (EAR_MARGIN_K), calibrated so each is 99% right among its confident validation windows. That makes USB-LS confident on 78% of its windows, I2C on 96-97% and PS/2 on 79-97%. CAN is confident on 0-2%, UART on 2-9% at most rates (23% at 9,600 baud, 51% at 2,400) and SPI on 1-38%: random edges on four pins look like SPI, so its margin has to be 185. With the 50 MHz weights it was 84-97%. All three are answered and mostly right (UART on 85-97% of answered windows from 2,400 baud to 3 Mbaud, CAN on 96-99%, SPI on 83-100%), but the class pins, which hold the last confident class, rarely show them. A host that knows its pins carry no noise can write a lower SPI margin (register 0xD1).
- **CAN is named only at the bit rates in its training,** 125, 250, 500 and 1,000 kbit/s. At seven other rates from 50 to 800 kbit/s the Ear names it on 28% of windows and mostly says UART. It is confident of a wrong name on 0.4% of them. Training on those rates too cost UART 13 points of recall.
- **Weights belong to one core clock.** The shipped ones are for 60 MHz. A host that runs the chip at another clock retrains with `shruti train --mhz` (`ear/README.md`).
- **Confident answers are nearly all right.** 57% of test windows are confident, 99.6% of them right. A host that writes only EAR_MARGIN gets one margin for every class.
- **Foreign traffic gets through the confident bit.** The margins were fitted to keep confident foreign windows at 5% on the calibration half; on the held-out half they reach 9.2% (8.0% with one margin).
- **A bus outside the training can be confidently misnamed.** WS2812 LED data is confident on every window as Manchester when the unused pins idle high, and on none when they idle low; random edges on four pins are confident on 5-8% (as SPI). A 20 kHz PWM is called UART, never confidently.
- **The out-of-distribution flag is uneven.** The logit floor flags every window of a 1 MHz clock and 41-100% of random edges on one pin, and none of the PWM, WS2812 or four-pin windows.
- **One stray pulse can spoil a window.** Intervals are measured against the shortest one in the window, so a pulse shorter than any of the bus's own shifts them all: a line that falls 4 cycles before the first LED bit makes that window a confident UART. The next window is unharmed. The 3-of-5 input filter removes pulses of up to 2 cycles, not longer ones (`ear/tests/test_teach.py`).
- **The held-out check fails.** A model trained without JTAG/SWD and PS/2 is confident on 56% of JTAG/SWD windows (as SPI) and 16% of PS/2 (as UART), even with every margin at its largest, 255. So a confident answer means "of the eight buses, this one", not "one of the eight buses".

## Repository layout

| Path | Contents |
| --- | --- |
| `docs/` | Architecture spec, block diagram, Tiny Tapeout datasheet text (`info.md`) |
| `isa/` | The instruction set as data: `isa.yaml` is the single source of truth for the ISS, the assembler and the RTL |
| `iss/` | Cycle-accurate Python instruction-set simulator (golden model) |
| `asm/` | Assembler and disassembler |
| `prove/` | Protocol contracts and the Z3-based prover (`shruti prove`) |
| `fw/` | Firmware library: UART, SPI, I2C, WS2812, DShot, Wiegand, PS/2 and 1-Wire, with their contracts, peer models and host-side encoders |
| `ear/` | Feature-extractor reference model, training pipeline, weight export, evaluation |
| `verify/` | Formal properties (SymbiYosys), planted-bug runs, the CI signoff gate |
| `fpga/` | Tang Nano 20K build: bitstream from the same RTL with the open Gowin toolchain; not yet run on a board |
| `src/`, `test/` | Tiny Tapeout RTL and cocotb tests (what the GDS and test actions build) |
| `synth/` | Early Yosys synthesis onto the CMOS5L cells |

## Build and test

```
cd test && make                  # RTL simulation with Icarus Verilog + cocotb
cd test && make GATES=yes        # gate-level simulation after the GDS action has run
make judge PYTHON=python         # the main claims in one go: proofs, a refusal, protocol tests
python -m pytest                 # ISS, assembler, firmware, prover, Ear, signoff gate
cd verify && sby -f em.sby prove # formal properties (needs SymbiYosys); verify/README.md
python -m ear.evaluate --write   # regenerate the Ear evaluation in ear/REPORT.md (about 20 min)
```

The GitHub Actions in `.github/workflows` run the tests, the formal properties, the LibreLane flow to GDS with a signoff check, the Tiny Tapeout precheck and the datasheet build on every push.
