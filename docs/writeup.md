# Shruti: a protocol emulator that listens before it speaks

Gautam Ramachandra, for the [Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/). Tiny Tapeout, IHP 130 nm CMOS5L, 8x4 tiles, 60 MHz.

A debugging tool that is attached to an unknown bus should not start by driving it. Shruti first recognises the bus, on the chip, from the timing of its edges. Then the host loads firmware for that bus, and it loads only firmware whose timing contract has been checked by a solver. Until both have happened no pin is driven.

The chip has four parts:

- two small programmable engines that speak (the **Event Machines**);
- a neural classifier that names the bus (the **Ear**);
- a trigger with a flight recorder (**Watch**);
- an SPI port through which a host loads all programs and weights.

**In one minute:**

| | | Shown by |
| --- | --- | --- |
| It names a bus before it speaks | I2C right on 94% of windows from real devices it was not trained on, UART 67%, SPI only 27% | recordings of 44 devices (section 4) |
| It loads only firmware whose timing is proved | 19 contracts, each for all data and every bit period in a range; 16 of them for any number of bytes | a solver, in minutes on a laptop (section 5) |
| New protocols need no new hardware | ten, written after the RTL was finished, from LEDs to a CAN node and a USB mouse | the RTL, sigrok's decoders, and 6,940 frames, packets and card reads recorded from real devices (section 6) |
| The loop closes | listens to an I2C master, names the bus, loads the proved target and answers the next poll | the RTL, with the host's own code (section 7) |
| It fits and it is fast enough | 59.6% of 8x4 tiles, 60 MHz with 1.96 ns to spare | the routed layout (section 9) |

To write a protocol of your own, [follow this page](new-protocol.md); it needs only Python. To check the claims, run `make judge`.

**What to believe.** Nothing here has run on silicon, on an FPGA board or against a real device. The claims come from models, the RTL, formal proofs and the routed netlist, and each says which. Two things have been measured on recordings that other people made of real hardware: how well the Ear names a bus (section 4), and whether the CAN, USB and Manchester receivers read what was on the wire (section 6).

## 1. The problem in one picture

A small programmable engine usually keeps time by counting its own instructions. After an edge, the next action lands some number of instructions later, so every path through the code to that action must be padded to the same length. Take an I2C master whose target holds the clock low for as long as it likes. When the clock rises, the master samples a bit, sometimes has a byte to store, and must let the clock fall 16 cycles after the rise:

```
                       the target lets go
                       v
SCL       _____________/~~~~~~~~~~~~~~~~\___________

counting  wait........|in|jmp|push|[13] |set 0          a byte is complete: 13 cycles of padding
          wait........|in|jmp|[14]      |set 0          it is not: 14, or the edge moves

Shruti    WAIT........T                 |               T := the cycle of the edge
                      |IN|JMP|PUSH|OUT 0 @T+16          both paths ask for T+16
                      |IN|JMP|OUT 0 @T+16               and get it
```

`WAIT` stores the hardware timestamp of the edge it matched in a register, T. Every timed action after it is an offset from T. The instructions between may take any number of cycles, as long as they finish before T+d; if they do not, a sticky LATE flag says so.

This is a design choice, not a new idea. NXP's eTPU has capture and match channels, XMOS ports have timed outputs, FlexPRET has timing instructions. In this competition Escapement schedules pin writes by absolute tick and LOOM has an event scheduler. What the choice buys here is that the timing obligation of an instruction is local. "Is T+d still in the future when this executes?" is one inequality over integers, which is what a solver is good at (section 5).

## 2. Architecture

![Block diagram](block-diagram.png)

Twelve pins (8 bidirectional, 4 input-only) pass a two-flop synchroniser and an optional glitch filter. Edges are stamped with a 24-bit counter that runs at the core clock, 16.7 ns a tick. The same stream feeds all three consumers. Only the engines drive pins, only the host loads programs and weights.

| Block | What it holds |
| --- | --- |
| Event Machine, two of them | 32 words of 16 bits, T, X, Y, bit period P, two shift registers, two scheduler slots, 4-byte FIFOs each way |
| Ear | 72 features of a window of 256 edges on 4 pins; a ternary network 72-8-8 (640 weights, 8 thresholds, 1,344 bits); 648 cycles per answer |
| Watch | 2 rule monitors, a trigger, a recorder of the last 16 events with all 12 pin levels |
| Host SPI | Mode 0, up to 7.5 MHz; every register in `host-interface.md` |

### The instruction set

Eleven instructions, one cycle each unless they block. `isa/isa.yaml` is the only definition: the simulator and the assembler read it, and the RTL is tested against it.

| Instruction | Effect |
| --- | --- |
| `WAIT pin, rise/fall/any/high/low [, 2^n]` | Block until it happens or 2^n cycles after T; T := that cycle; snapshot all 12 pins |
| `OUT pin, 0/1/OSR/~OSR @T+d` | Arm a slot that drives the pin at T+d; the program goes on |
| `IN pin @T+d` or `@snap` | Sample at T+d, or as the pin was at the edge |
| `ADDT d` or `P[/2/4/8] [, now]` | Move T; with `now`, never into the past |
| `SHIFT`, `PULL`, `PUSH` | Word length and bit order; bytes from and to the host |
| `SET`, `JMP`, `SYNC`, `HALT` | Pin modes and counters; branches on pins, counters and flags; four flags shared with the other engine and the host |

A UART transmitter is 12 words. Its bit loop is three of them:

```
top:    PULL  block              ; next byte from the host
        ADDT  2, now             ; T: two cycles from now, or the end of the last stop bit
        OUT   tx, 0 @T+0         ; start bit
bit:    ADDT  P
        OUT   tx, OSR @T+0       ; the next data bit
        JMP   !OSRE, bit
        ADDT  P
        OUT   tx, 1 @T+0         ; stop bit
        ADDT  P
        JMP   top
```

The loop has no delay to tune. The bit period is a register that the host writes, so one program serves every baud rate.

## 3. What it speaks

| Protocol | Roles and settings | Words |
| --- | --- | --- |
| UART | Transmit and receive, 300 baud to 3 Mbaud | 12, 17 |
| SPI | Master and slave, modes 0-3, any number of bytes per select | 19 (20), 15 or 18 |
| I2C | Master at 100 and 400 kHz with reads and repeated START; target with clock stretching, writes and reads | 19, 32 + 23 |
| WS2812, DShot, Wiegand, PS/2 device, 1-Wire master, JTAG, SWD, RC-5, Manchester, CAN, low-speed USB | Written after the RTL was finished (section 6) | 11 to 32 |

Two protocols run at once, one per engine, or one protocol uses both.

Each program is tested up to four ways: on the instruction set simulator against a model of the device at the other end; by the prover against its contract; on the RTL against the same device models; and by sigrok's decoders reading the RTL's pins. The last one matters because it shares nothing with this project. The device models and the firmware have the same author, and a misread datasheet would be in both. sigrok's decoders agreed on every protocol they know: UART, SPI in all four modes, I2C at both speeds, WS2812, 1-Wire, PS/2, Wiegand, JTAG, SWD, RC-5, CAN and USB, down to the flash ID and the temperature inside the frames (`test/test_sigrok.py`, `test/test_buses.py`).

## 4. Listening

### How it works

For each of its four pins the Ear keeps a histogram of the time between edges, in octaves of the shortest interval in the window. A UART at 9,600 baud and one at 1 Mbaud then look the same. It adds each pin's shortest and longest interval, its share of time high, and how often an edge on one pin closely follows an edge on another. The pins are sorted by activity first, so the wiring does not matter.

The network has weights of -1, 0 and +1 and needs no multiplier. The host loads it over SPI and can replace it: learning a new bus needs no new chip. `python -m shruti teach` retrains it from a logic analyser's recordings. As an example it was taught WS2812 from recordings of this project's own LED firmware, in the place of one class. It then named all 3,696 windows of new frames, 97% of them confidently. The price was accuracy on others: I2C on simulated buses fell from 85% to 71%.

An answer comes with a **confident** flag: the best score beats the second by a margin that is set per class so that 99% of confident answers are right on validation data. The class pins show confident answers only.

### Simulated buses and real devices

The first weights were trained on simulated buses only, and on simulated buses they were right 94.8% of the time. Before any board was at hand there was another way to meet real devices: the [sigrok](https://sigrok.org) project publishes recordings that logic analysers made of real hardware. 410 of them, from 83 devices, are long enough and sampled finely enough to be cut into windows as the chip would (`ear/real.yaml` lists them). On those the first weights named UART right on 60% of windows, and SPI on 6%.

**The simulator had been too tidy.** Its data was random bytes, where real devices send repeats, counters, text and long runs of zeros. Its SPI data always moved one cycle after the clock, and its JTAG data in the same cycle, so the network had learned to tell two simulators apart, not two buses. Both were corrected. On the corrected simulator the first weights fell from 94.8% to 75.4%, which is closer to the truth about them.

The shipped weights are trained on the corrected simulator plus recordings from half of the devices. The other half, 44 of the 83, was drawn by a hash of the device's name before any training on real windows, and was scored once, at the end. Every device counts the same, whatever the length of its recordings.

| | Simulated, held out: right | Real devices held out | First weights: right | Shipped weights: right | Confident | Right when confident |
| --- | --- | --- | --- | --- | --- | --- |
| I2C | 85% | 12 | 75% | **94%** | 20% | 100% |
| UART | 70% | 11 | 60% | **67%** | 13% | 75% |
| SPI | 82% | 6 | 6% | **27%** | 4% | 89% |
| Low-speed USB | 99% | 2 | 97% | 97% | 96% | 100% |
| Manchester | 74% | 1 | 0% | 0% | 20% | 0% |
| CAN | 92% | 1 | 0% | 0% | 19% | 0% |
| JTAG/SWD | 72% | 1 | 100% | 67% | 0% | - |
| PS/2 | 100% | 1 | 100% | 0% | 0% | - |

What to read from it:

- **I2C is recognised on real hardware,** and it is the bus that the demonstration in section 7 answers on.
- **SPI is mostly not.** Half of the windows are called JTAG, which is a clock with data lines too. The Ear sees edge timing, not what a chip select means.
- **The last four rows say little.** They rest on one device each. The PS/2 keyboard, the CAN bus and the DALI bus that stands for Manchester are named wrong throughout.
- **One device had to go.** Until 30 December the Manchester row had a second device, a remote control, and said 17%. Its recordings had been read from the wrong signal, which carries the 36 kHz carrier and not the code. On the right one they are too short for a single window. The weights and the draw are the same as before.
- **It got more cautious.** The first weights were confident on 48% of windows from buses that are none of the eight, the shipped ones on 24%; nearly all of that is full-speed USB called low-speed USB.

The two confusion matrices are side by side in [`ear/REPORT.md`](../ear/REPORT.md).

### What a host should act on

A single confident window is not enough to start driving a bus. The host software waits for three in a row with the same name. On the 225 held-out recordings:

| | First weights | Shipped weights |
| --- | --- | --- |
| Recordings given a wrong name | 25 | 3 (two of full-speed USB as low-speed USB, one of CAN as UART) |
| Of the 32 devices that are not I2C, called I2C | 0 | 0 |
| The same with one confident window instead of three | 3 | 1, an RS-485 bus |
| Of the 12 I2C devices, called I2C before the recording ends | 8 | 4 |

The last row is the price. The recordings are short, at most 40 windows here. On a live bus the host goes on listening.

## 5. Speaking safely

A contract states what a program must do on its pins, in a file beside the program:

```
# ws2812.s, shortened: 8 pulses per byte, each bit lasts 4P
guarantee:
  never: [LATE, UNF, HALT]
  frames:
    start: {within: 6}                                    # cycles after the byte arrives
    length: "32*P"
    waveform:
      - {from: "4*(k-1)*P",     to: "(4*(k-1)+1)*P", level: 1,        k: "1..8"}
      - {from: "(4*(k-1)+1)*P", to: "(4*(k-1)+2)*P", level: "d[8-k]", k: "1..8"}
      - {from: "(4*(k-1)+2)*P", to: "4*k*P",         level: 0,        k: "1..8"}
device:                                                   # WS2812B datasheet, in us
  - {what: high for a 0, is: "P",   min: 0.22, max: 0.38}
  - {what: high for a 1, is: "2*P", min: 0.58, max: 1.0}
```

`python -m shruti prove` runs the simulator's semantics on symbols instead of numbers: the bit period, the data and the arrival times stay unknown. It asks Z3 for values that break the contract. For the UART it proves the first byte from reset, then that one more byte from any state the loop can be in is correct and leaves the loop in such a state again. That covers any number of bytes, for any data, at any P from 8 to 65,535.

If it finds a violation, it replays it on the simulator and draws it. This is `ws2812.s` with one line removed:

```
ws2812.s, P = 16, word 0xA5
broken: a bit is low for P, not 2P
contract violated

cycle 0, 2 cycles per column
B1 want .__/~~~~~~~~~~~~~~~\_______________/~~~~~~~\____________________
B1 got  ___/~~~~~~~~~~~~~~~\_______/~~~~~~~\_______________/~~~~~~~~~~~~
                                   ^ cycle 54: want 0, got 1
```

`shruti load` turns a program into the host's SPI writes only if exactly those words are proved and the bit period is in the proved range. `shruti solve` finds the bit period from the device's limits and the core clock, or names the two limits that contradict each other.

**What the proofs do not cover:**

- They are about the instruction set's definition. That the RTL implements it is shown by cycle-exact comparison on random programs and by 27 properties of the engine proved in SymbiYosys, not by one proof from end to end.
- The I2C target is two programs with a proof each. That the two together make a correct target is an argument on paper, checked by simulation.
- The PS/2 device is proved while the PC leaves the clock alone; taking the clock is tested. The bus-free time between two I2C transactions is measured, not proved.
- Three contracts cover two bytes from reset and not any number: the UART receiver, the SPI master and the write-only I2C master. The 19-word I2C master, which also reads, is proved for any sequence of bus steps.
- The CAN, USB and Manchester programs have no contract, and `shruti load` refuses them. The receivers wait for an edge with a time limit, which the prover does not support.
- A contract can be wrong. Two were (section 8).

The idea of checking code before it is allowed to run goes back to proof-carrying code (Necula and Lee, 1996), with a difference: no proof travels with the program here. The host runs the prover, so the prover must be trusted. MarcosAsh's entry in this competition refuses unproved firmware on the chip itself, which Shruti does not.

## 6. Flexibility after the hardware was finished

The Verilog has not changed since commit 733f9ab. These programs came later, as firmware only ([after-the-rtl.md](after-the-rtl.md); `git diff 733f9ab HEAD -- 'src/*.v' isa/` prints nothing). [new-protocol.md](new-protocol.md) shows how one is written, proved and loaded.

| Protocol | Words | Proved for | Checked by, all of them on the RTL too |
| --- | --- | --- | --- |
| WS2812 LEDs | 13 | any number of bytes | datasheet limits on every pulse; sigrok |
| DShot motor commands | 17 | any number of frames | pulse widths, checksum |
| Wiegand card reader | 15 | any number of frames | pulse and gap limits, parity; sigrok |
| PS/2 keyboard | 22 | any number of frames, with the clock left alone | a PC model that takes the clock at any moment; sigrok |
| 1-Wire master with search | 18, 18 and 19 | any number of slots; resets | a DS18B20 at both ends of its timing range; sigrok |
| Reads from the I2C target | 23 | any number of transactions | an I2C master with repeated START |
| JTAG master, 5 MHz | 16 | any number of words | two TAPs in a chain; sigrok |
| SWD master, 2.5 MHz | 26 | any number of words | a debug port with WAIT and parity; sigrok |
| RC-5 remote control | 12 | any number of frames | every half bit; sigrok |
| Manchester receiver | 11 | not proved | a remote control, ten RFID cards and a DALI bus, recorded |
| CAN 2.0 node | 32 and 23 | not proved | nodes that arbitrate and check; sigrok; 442 recorded frames |
| Low-speed USB device | 23 and 32 | not proved | a PC that enumerates a mouse; sigrok; 6,317 recorded packets |

![CAN arbitration on the pins of the RTL](can-arbitration.svg)

![A USB packet and the chip's answer on the pins of the RTL](usb-answer.svg)

**CAN and USB are split between chip and host.** The engines do what has a deadline in cycles: bit timing, stuffing, arbitration, the end of a packet. The host does what has a deadline in bytes: CRCs, addresses, the decision to answer. Two deadlines cross the SPI link. Both were measured on the RTL, and again on the routed netlist, with the same result:

- A CAN frame must be acknowledged within one bit time of its last CRC bit. At 125 kbit/s the host's answer arrives 1.9 us before the last moment. At 250 kbit/s and more it would be late, so the chip then listens and sends while another node acknowledges.
- A USB device must answer within 6.5 bit times. The chip's answers start after 6.3, if the host needs 0.5 us to check a packet.

**On recordings.** The receivers were also played recordings of real devices from the sigrok project and compared with sigrok's own decoders, frame by frame: 442 CAN frames, 6,317 USB packets, 56 frames of a remote control, 98 readings of RFID cards and 27 DALI bytes. All but one are the same. The exception is a remote control frame with noise in it, which sigrok refuses and the chip misreads. One recording found a bug: the USB receiver took a line that was already idle for a packet that never ends.

A protocol may be longer than a program. The host can change one engine's program while the other carries on: one engine runs a 1-Wire master of 55 words in three proved programs.

**What does not fit, with the arithmetic at 60 MHz:**

| Protocol | Why not |
| --- | --- |
| 10BASE-T Ethernet | 3 cycles per half bit, about one instruction per edge. And the host link carries 7.5 Mbit/s against a line rate of 10, with 4 bytes of buffer: a frame would run dry |
| Full-speed USB | 5 cycles per bit; the UART receiver alone needs 9 |

Until 30 December this table also listed CAN and low-speed USB, on an estimate that the CRC would not fit. It does not, and it does not have to: a CRC has no deadline in cycles, so the host can do it.

## 7. The loop closed

`host/` is the software for the microcontroller next to the chip, in MicroPython. Its demo does what the title says:

1. Load the Ear's weights, start it, and wait. No engine runs and no pin is driven.
2. If three windows in a row are confidently the same bus, and a proved program for that bus was packed, load it and start it.
3. Otherwise stay silent.

`python -m host.pack` runs on the computer. It proves the programs and writes a folder for the board, which then holds only words that were proved.

This loop runs against the RTL today, driven by the same Python file that a board would run (`test/test_host.py`):

```
master     polls device 0x50 again and again; nobody answers            42 polls, no ACK
Ear        window .. window .. I2C, confident x3                        after 1.28 ms
host       loads i2c_target.s and i2c_target_read.s, starts both engines
master     next poll: ACK. Reads three registers, writes one, reads them again: all right
```

In the same test on an SPI bus and on random noise, no engine starts and no pin is driven at any cycle.

**With real traffic.** Two of the held-out recordings are also played to the RTL's pins, under the same host code. The chip hears an AD5258 potentiometer talk I2C, names it, and the host starts the proved target. It hears a TEMPer thermometer's USB traffic, names it low-speed USB, and stays silent, because only proved firmware is packed for the board and the USB programs are not proved. These two were picked because they are short enough to simulate and are among those that the Ear names; section 4 has the figures for all of them.

**What this does not show:** the loop has not run on a board, and nothing has answered a real master. A recording can be listened to, not talked to.

## 8. Verification, and what it found

| Layer | What it compares | What it found |
| --- | --- | --- |
| Instruction set review | the ISA against the spec, before any code | 18 disagreements, among them a timeout register that did not exist |
| Simulator with device models | firmware against the device it talks to | 6 bugs, for example level waits in the I2C master that broke after a stretched clock |
| Building and measuring | synthesis, timing, datasheets | 6, for example a WS2812 pulse right for the old part and wrong for the current one |
| Prover | firmware against its contract | 0 in shipped programs |
| Comparing the prover with random runs | proofs against the simulator | 5 holes in contracts and proofs |
| Recordings of real devices | receivers against sigrok's decoders | 2: a USB receiver that never gave up, a wrong label in the Ear's test set |
| RTL against the reference models, every cycle | Event Machines, Ear, Watch | 2 in the Ear, 0 in the engines and Watch |
| Gate-level simulation of the netlist | the same tests after synthesis | 2, one of them an unreset counter that RTL simulation cannot see |
| Formal properties of the engine | 27, by induction | 0 |

Mistakes in documents and in tools are counted there too: the full table with every entry is in `verification-log.md`.

A zero may mean that the method is blind. So the prover, the formal properties and the tests were given planted bugs, one at a time, and the log lists them with what caught each. Several test suites failed this at first and were extended: the random tests of the engines missed 3 bugs in the FIFOs, those of Watch missed 5 of 15.

**Four mistakes worth telling:**

- **The Ear's divider was off by one.** It divided by the window's length plus one. The result is rounded down, so it was nearly always the same, and every test that looked at the class passed. Two planted bugs in the divider got through the tests as well, so windows were built that sit exactly on the divider's corners. On their first run those found the real bug.
- **A proof that proved the wrong thing.** The SPI slave's contract said that MISO stays released during a select it ignores. The proof passed. Random selects on the simulator then showed MISO still driven in the first cycle of the next select. Nothing in the proof had looked at that cycle. The I2C target's proofs, written next, were compared with random runs for 246 one-instruction changes of the two programs. Anything that is proved but fails in simulation is a hole, and four more came out.
- **The counters that woke up unknown.** All tests of the RTL passed. In the simulation of the netlist the Ear's first answer was unknown, because the counters of its multiply stage had no reset. A chip would have started with whatever they held.
- **A wrong label that looked like a result.** The Ear's score on a recorded remote control was poor, and it was published as such. Writing a receiver for the same remote showed why: the recording has two signals, and the score was for the one with the carrier. Correcting the label removed the device, and that nearly made things worse: the draw that decides who is held out then moved an RFID card, which the weights had been trained on, into the test, where it scored 100%. The draw is now pinned to the one that was trained with.

To check the main claims on a fresh clone: `make judge` (proofs, a refused program, protocol tests).

## 9. Physical design

| | |
| --- | --- |
| Tiles | 8x4 (1,724 x 711 um), 59.6% utilisation |
| Clock | 60 MHz; setup slack +1.96 ns slow, +7.39 typical, +9.83 fast; worst hold slack +0.10 ns |
| Cells | 719,491 um2, flip-flops only, no SRAM |
| Checks | 0 DRC, 0 antenna, 0 LVS errors; precheck passes; the gate-level tests pass on the routed netlist |
| Power | 24.9 mW estimated |
| Flow | Tiny Tapeout's `ttihp27a` action, LibreLane 3.1.0 |

The design was closed at 50 MHz first (+5.19 ns). The demo board makes 60 MHz, so the limit for moving was fixed before the run: at least +1.0 ns at the slow corner, one attempt. The Verilog did not change, but three things that belong to a clock did: the bit periods, the UART build for 300 baud and the Ear's weights. The weights were the surprise. With those for 50 MHz the Ear named CAN right on 18% of windows instead of 90%, which a script found before the layout was committed to.

**What could still go wrong on silicon.** The pads of this process are not characterised yet; the organisers estimate about 10 ns for the round trip through pads and multiplexer. If they are slower, the host lowers the clock and loads other bit periods and weights. The organisers measured one board's clock at +92 ppm, which matters to none of the protocols here. State is lost when another project is selected, so the host loads everything again.

The same Verilog builds for a Tang Nano 20K FPGA at 60 MHz with open tools (61% of the LUTs, 68 MHz estimated). It has not run on a board.

## 10. Limits

- No real device has been on the other end of a wire yet, for any protocol.
- The Ear names I2C and low-speed USB well on recorded real devices, UART on two windows in three, and SPI poorly. CAN, PS/2, JTAG and Manchester have one device each in the test, too few to judge.
- A bus that is none of the eight can be named confidently as one of them. A second flag is meant to catch that and mostly does not. "Confident" means "of these eight, this one".
- CAN is named only near the four bit rates in its training, and never confidently in any test on simulated buses, so it does not appear on the class pins. UART is confident on 0 to 2% of simulated windows, and 13% of recorded ones.
- The Ear must see a running bus. It needs 256 edges, or 65,536 ticks of a prescaler that the host sets, so a slow or quiet bus takes longer or gets no answer.
- A window with one stray pulse shorter than any of the bus's own can be misnamed, because all times are measured against the shortest.
- Weights belong to one core clock.
- Watch has 2 monitors and 16 entries; the planned 4 and 32 would have passed 65% utilisation.
- CAN and USB depend on a host that keeps up: the chip can acknowledge CAN frames at 125 kbit/s only, and with both engines busy the SPI link follows frames without pauses up to 250 kbit/s. USB answers are 0.2 bit times inside the limit.
- 32 words is small. Programs that need more are split across engines or changed by the host between transactions.

## 11. Prior art

- **Time as an operand:** NXP eTPU (capture and match channels), XMOS xCORE (timed and timestamped ports), FlexPRET (`delay_until`), TI's PRU for deterministic I/O in general, and the RP2040's PIO, whose size and spirit the Event Machine follows.
- **Naming a bus:** SCHUTZWERK's PROBoter tells UART, 1-Wire, I2C and SPI apart by rules on a host; patent US12282446 claims telling UART, I2C and SPI apart from signal edges; sigrok guesses bit rates. A search on 24 December 2026 found no other entry and no published programmable I/O engine with a learned classifier on the chip. It covered public repositories and papers, not private entries.
- **In this competition:** Wirelingo captures on the chip and decodes on the host to clone an I2C target, the nearest thing to the loop in section 7, and had also shown protocols added after its freeze when we looked on 24 December. Escapement proves that its scheduler is never late for any firmware. MarcosAsh's entry refuses unproved firmware in hardware.
- **Tools this stands on:** Yosys, SymbiYosys, Z3, cocotb, Icarus Verilog, LibreLane, the IHP open PDK, sigrok and its public example captures, Apicula and nextpnr.
