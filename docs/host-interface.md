# Host interface

The host (the demo board's microcontroller, or any SPI master) loads programs, sets up and starts the Event Machines, feeds their TX FIFOs and drains their RX FIFOs over a 3-wire SPI port. RTL: `src/shruti_spi.v` and the register map in `src/project.v`. Tests: `test/test.py` through the harness in `test/harness.py`.

## Pins

| Pin | Signal |
| --- | --- |
| ui_in[0] | SCK |
| ui_in[1] | MOSI |
| ui_in[2] | CS_n |
| uo_out[0] | MISO |
| ui_in[3] | Watch trigger-in: a rising edge triggers Watch if SRC enables it |
| uo_out[1] | IRQ: high while any Event Machine is halted or Watch's recorder is frozen |
| uo_out[2] | Watch trigger-out: high from the cycle after Watch triggers until the host writes WATCH_CTRL |
| uo_out[3] | Ear confident |
| uo_out[6:4] | Ear class: the last window that was confident and not out-of-distribution, 0 after reset. EAR_RESULT has the latest window's class |
| uo_out[7] | Ear out-of-distribution |

## SPI protocol

Mode 0 (SCK idles low, data sampled on the rising edge), MSB first. The chip synchronises SCK, MOSI and CS_n into its clock domain and detects SCK edges there, so **SCK must be at most core clock / 8** (7.5 MHz at 60 MHz). Every test runs at exactly core clock / 8; faster rates are not claimed.

A transaction is CS_n low, then:

1. a command byte: `0x00` write, `0x80` read (bits 6..0 are reserved, send 0);
2. an address byte;
3. any number of data bytes.

The address increments after each data byte, except at the ports (the EM FIFOs at `+6` and `+7`, and the Ear's WEIGHTS and FEATURES), where it stays put so a burst goes to the same port. CS_n high ends the transaction.

On a read, MISO changes shortly after each SCK rising edge, and the master samples it on the next rising edge. A read of the RX FIFO port removes a byte only when the host clocks that byte's first bit, so ending a burst early never loses data.

## Register map

| Address | Name | Access | Contents |
| --- | --- | --- | --- |
| 0x00-0x3F | PROG0 | W | EM0 program, 32 words. Low byte at the even address, high byte at the odd one; the word is written when its high byte arrives |
| 0x40-0x7F | PROG1 | W | EM1 program |
| 0x80 + n | EM0 | | EM0 registers, below |
| 0x90 + n | EM1 | | EM1 registers, below |
| 0xA0 | SYNC | R/W | The four SYNC flags, bits 3..0. A write sets all four |
| 0xA1 | FILTER | R/W | Input filter for all 12 pins: 0 bypass, 1 2-of-3 majority, 2 3-of-5 majority |
| 0xA2 | RELEASE | W / R | Write: stop driving the B pins set in the mask. Read: the B pins' output enables |
| 0xA3 | LEVELS | R | Filtered levels of B0-B7 |
| 0xA4 | ID | R | 0x53 ("S") |
| 0xA5 | VERSION | R | ISA version, 0x11 for v1.1 |
| 0xA6 | RUN_ALL | R/W | RUN for both EMs, bit 1 EM1 and bit 0 EM0, so both start in the same cycle |

| 0xB0 | EAR_CTRL | R/W | Bit 0 EN, bit 1 HOLD. Reads {HELD, PAUSING, HOLD, EN} |
| 0xB1, 0xB2 | EAR_SEL | R/W | The Ear's 4 pins, 4 bits each (0-11 = B0-B7, M0-M3): pin 0 in 0xB1[3:0], pin 1 in 0xB1[7:4], pin 2 in 0xB2[3:0], pin 3 in 0xB2[7:4] |
| 0xB3 | EAR_SHIFT | R/W | Hidden-layer requantisation shift, 0-15 |
| 0xB4 | EAR_MARGIN | R/W | Confidence margin, 0-255. A write sets every class's margin (EAR_MARGIN_K); a read returns class 0's |
| 0xB5, 0xB6 | EAR_FLOOR | R/W | Out-of-distribution floor, 12-bit signed |
| 0xB7, 0xB8 | EAR_MIN_EDGES | R/W | Activity gate, 0-256 |
| 0xB9 | EAR_WEIGHTS | W | Weight chain port: 160 bytes in chain order, while the Ear is disabled and not pausing |
| 0xBA | EAR_RESULT | R | {VALID, 0, 0, OOD, CONFIDENT, CLASS[2:0]} of the latest window |
| 0xBB, 0xBC | EAR_BEST | R | The latest window's best logit, 16-bit signed |
| 0xBD | EAR_WINDOWS | R | Windows classified since reset, wrapping at 256 |
| 0xBE | EAR_FEATURES | R / W | Read: the next of the 72 features in canonical order. Write: restart at feature 0 |
| 0xBF | EAR_EDGES | R | Edges in the current or held window, saturating at 255 |
| 0xC0-0xC7 | EAR_THR | R/W | Hidden-unit thresholds B[0..7], signed bytes |
| 0xC8 | EAR_CFG | R/W | Bits 1:0, the prescaler: 0, 1, 2, 3 for 1, 4, 16, 64 cycles per tick (window times count ticks, so slow buses close windows on edges). Change it while the Ear is disabled |
| 0xD0-0xD7 | EAR_MARGIN_K | R/W | Class k's confidence margin at 0xD0 + k, 0-255: a window called class k is confident when its best logit beats the second by at least this. 8 after reset |

The Ear's result also drives the output pins: `uo_out[6:4]` is the class, `uo_out[3]` the confident flag and `uo_out[7]` the out-of-distribution flag. The definition, timing and HOLD mode are in ear/SPEC.md.

Watch, cut level (src/shruti_watch.v; definitions and timing in watch/SPEC.md):

| Address | Name | Access | Contents |
| --- | --- | --- | --- |
| 0xE0 | WATCH_CTRL | R/W | Write with bit 1 TRIG set: trigger now, if armed; nothing else changes. Otherwise bit 0 ARM: 1 clears the recorder and arms, 0 disarms (entries stay); either clears TRIGGERED, FROZEN, IRQ and trigger-out. Reads {FROZEN, TRIGGERED, ARMED} |
| 0xE1 | WATCH_SRC | R/W | Trigger sources: bit 0 monitor 0, 1 monitor 1, 2 Ear OOD rising, 3 Ear class-pin change, 4 trigger-in rising |
| 0xE2 | WATCH_POST | R/W | Entries kept after the trigger, 0-15 |
| 0xE3 | WATCH_CAUSE | R | The sources that fired in the trigger cycle |
| 0xE4 | WATCH_COUNT | R | Valid recorder entries, 0-16 |
| 0xE5-0xE7 | WATCH_TTIME | R | Timestamp of the trigger cycle, 24 bits, low byte first |
| 0xE8, 0xE9 | WATCH_PINS | R/W | Pins whose edges are recorded: B0-B7, then M0-M3 in bits 3:0. All after reset |
| 0xEA | WATCH_DATA | R / W | Read port: the recorder oldest entry first, 4 bytes each (timestamp low, high, B0-B7, M0-M3); 0 past the last entry. Write: restart |
| 0xEC, 0xED | WATCH_HITS | R / W | Monitor 0 and 1 hit counters, saturating at 255; a write clears |
| 0xF0-0xF7, 0xF8-0xFF | WATCH_MON0, WATCH_MON1 | R/W | Per monitor: +0 CFG {SYNC action, 0, edge[1:0] (0 off, 1 rise, 2 fall, 3 any), PIN[3:0]}; +1 SYNC flag index; +2/+3 guard mask; +4/+5 guard value (12 bits each); +6 shortest and +7 longest interval code (the Ear's 6-bit log code; 0 and 63 after reset) |

Per Event Machine (offset from 0x80 or 0x90):

| Offset | Name | Access | Contents |
| --- | --- | --- | --- |
| +0 | CTRL | R/W | Bit 0 RUN. Reads {HALTED, RUN} |
| +1 | FLAGS | R / W1C | Reads {UNF, OVF, LATE, TO}. Writing 1 to bit 1, 2 or 3 clears LATE, OVF or UNF |
| +2, +3 | P | R/W | Bit period P, low byte then high byte |
| +4 | CFG_OUT | R/W | {AUTOPULL, OUT_MSB, OUT_N[3:0]} |
| +5 | CFG_IN | R/W | {AUTOPUSH, IN_MSB, IN_N[3:0]} |
| +6 | TXFIFO | W / R | Write: push a byte. Read: the TX FIFO byte count |
| +7 | RXFIFO | R | Pop a byte |
| +8 | RXCOUNT | R | RX FIFO byte count |
| +9 | PC | R | Program counter |
| +A, +B | X | R | X register |
| +C, +D | Y | R | Y register |

## Starting and stopping

RUN = 0 holds an EM in the ISA's reset state:
- PC 0, and T tracking the counter;
- X and Y 0, and all flags clear;
- OSR and ISR empty, all pins push-pull, and both scheduler slots free.

P, the CFG fields and both FIFOs keep their contents, so the host sets them up while the EM is stopped. Setting RUN starts the EM at PC 0. Clearing it returns the EM to the reset state, which also clears its sticky flags.

Chip reset leaves program memory undefined, so load all 32 words before starting an EM. Flip-flops do not power up to 0. On the demo board a deselected design is powered down and loses its state, so after selecting it again the host resets it and reloads the programs, P, CFG and the Ear's weights, thresholds and configuration. Pins an EM has driven stay driven after it stops; write RELEASE to let them go.

## Changing the program

An engine holds 32 words, and the host can put another program into it while the other engine, the Ear and Watch carry on. `test/test_protocols.py::one_engine_three_programs` runs a 1-Wire master of three programs, 55 words in all, on one engine this way.

1. Wait until the old program is idle: its last frame is over, not only answered. A program may push its answer before its last edge; `onewire.s` returns a bit 9P before it lets go of the line.
2. Write 0 to CTRL. Pins stay as they are: a driven pin keeps its level and a released open-drain pin stays released.
3. Write the program words that differ, then P, CFG_OUT and CFG_IN.
4. Write 1 to CTRL.

`python -m shruti load NEW --after OLD.contract.yaml[:P]` proves both programs and prints the wait and these writes. The wait comes from the old contract, which says how long a frame takes and that the lines then stay idle until the next one. RUN = 0 is the state from which the new program's proof starts, so the proof holds after a change too. It is refused if a line that both programs use idles at different levels, and for contracts without frames of a fixed length (SPI, I2C and the UART receiver).

At 60 MHz with SCK at 7.5 MHz, changing the 2 words between 1-Wire bytes and single bits takes 18 us, the 12 words between a reset and either takes 44 us, and a full load of 32 words 82 us.

## Timing

A register write takes effect 4 core cycles after the SCK rising edge that clocks in the data byte's last bit. That is two synchroniser flops, the edge detector and the write strobe. The first cycle of a run is therefore that edge plus 4, and the tests use this to line the chip up with the ISS cycle for cycle.

In ISS terms (`iss/sim.py`), a write or FIFO read in effect from chip cycle w is a host action at ISS cycle w, which lands before the Event Machines execute in that cycle.

**TX FIFO full.** A byte written to a full TX FIFO is dropped. It is kept if the EM pulls a byte in the same cycle the write strobe fires. `Sim(host_tx_drop=True)` models this, and `test/test.py::tx_fifo_write_in_the_cycle_of_a_pull` checks the cycles before, at and after the pull. Poll the TX count (`+6`) before writing when the FIFO may be full.
