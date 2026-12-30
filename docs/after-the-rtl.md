# Protocols written after the hardware was finished

The Verilog in `src/` has not changed since commit 733f9ab. Everything on this page was written after that commit, as firmware only, so it shows what the finished chip can be taught rather than what it was designed for. To check: `git diff 733f9ab HEAD -- 'src/*.v' isa/` prints nothing. (The clock moved from 50 to 60 MHz on 28 Dec: that is a setting in `src/config.json` and `info.yaml`, not in the Verilog.)

To write one of your own, start with [Teach the chip a new protocol](new-protocol.md).

| Protocol | Program | Words of 32 | Proved, for any number of frames | Device model that checks it | On the RTL |
| --- | --- | --- | --- | --- | --- |
| WS2812 LEDs | `ws2812.s` | 13, or 12 for original parts | P = 6..4,000 | LED holding every pulse to the datasheet of its generation | yes |
| DShot motor commands | `dshot.s` | 17 | P = 16..8,000 | speed controller: pulse widths, bit time, checksum | yes, DShot600 at full speed |
| Wiegand card reader | `wiegand.s` | 15 | P = 4..65,535 | door controller: pulse and gap limits, both parity bits | yes, time scaled |
| PS/2 keyboard or mouse | `ps2_device.s` | 22 | P = 24..65,535, while the PC leaves the clock alone | PC: clock and data limits, and taking the clock at any moment | yes, time scaled |
| 1-Wire master, with Search ROM | `onewire.s` | 18 for bytes, 18 for single bits, 19 for resets: on both engines, or on one that the host reloads | P = 30..65,535; resets P = 6..49,000 | DS18B20 thermometer at both ends of its own timing ranges | yes, time scaled |
| I2C target that can be read | `i2c_target_read.s` beside `i2c_target.s` | 23 and 32, one engine each | any master with SCL high for 4 cycles and low for 12; P is not used | I2C master reading registers after a repeated START | yes |
| JTAG master | `jtag.s` | 16 | P = 6..65,535 (5 MHz) | a chain of two TAPs, as in an STM32F103 | yes, 5 MHz |
| SWD master | `swd.s` | 26 | P = 12..65,535 (2.5 MHz) | debug port with parity, WAIT and FAULT, and a check that the two ends never drive at once | yes, 2.5 MHz |
| RC-5 remote control | `rc5_tx.s` | 12 | P = 4..65,535 | levels of every half bit | yes, time scaled |
| Manchester receiver: RC-5, EM4100 cards, DALI | `manchester_rx.s` | 11 | no | a sender whose clock is a fifth off, or whose edges come late | yes, time scaled |
| CAN 2.0, both frame formats | `can_rx.s`, `can_tx.s` | 32 and 23, one engine each | no | nodes that arbitrate, acknowledge and check the CRC, clocks 0.5% off | yes, 125 and 250 kbit/s |
| Low-speed USB device | `usb_ls_rx.s`, `usb_ls_tx.s` | 23 and 32, one engine each | no | a PC that resets, enumerates and polls a mouse, clock 1.5% off | yes |

The programs that are not proved wait for an edge with a time limit, which the prover does not support. They are tested, with planted bugs, and `shruti load` refuses them; load them with `fw.load` and `host/`.

"Time scaled" means that P and the device model's clock are both smaller by the same factor (10 for 1-Wire and PS/2, 125 for Wiegand, 200 for RC-5), so the simulation ends in seconds; all ratios and limits are the real ones. Nothing here has run on a real device yet. The right P for a given core clock comes from the same limits: `python -m shruti solve fw/ws2812.s --mhz 60`.

## Who does what

The engines do everything that has a deadline in cycles. What is left for the host is bytes.

| Protocol | In the engine | In the host (`fw/host.py`, or your code) |
| --- | --- | --- |
| UART | start and stop bits, sampling | bytes |
| SPI, I2C | clock, select, START, STOP, ACK, waiting for a stretched clock | bytes; I2C master: the list of steps; I2C target: whether to ACK |
| WS2812, DShot, Wiegand, PS/2 | every pulse and its spacing | bytes, checksum or parity |
| 1-Wire | slots, resets | which program, the search, the CRC |
| JTAG, SWD | clock, data, turnaround of SWDIO | TMS sequences; requests, parity, retries |
| CAN | bit timing with resynchronisation, stuffing, arbitration, driving the ACK slot | building the frame, the CRC, the decision to acknowledge |
| Low-speed USB | NRZI, stuffing, SYNC, end of packet, turnaround of the bus | CRCs, addresses, descriptors, when to answer |
| RC-5, other Manchester | code and decode, finding the middle of a bit | meaning of the bits |

Two of these split a deadline with the host, and there the SPI link sets the limits. They were measured on the RTL with SPI at 7.5 MHz:

- **CAN acknowledge.** The host has one bit time after the last CRC bit to read it, check it and answer. At 125 kbit/s the answer is in 1.9 us before the last moment, if the host has the read already under way. At 250 kbit/s and above it is too late, so there the chip can listen, send and take part in arbitration, but some other node must acknowledge. This works for 11-bit identifiers, whose last CRC bit completes a byte.
- **CAN traffic.** Between two frames with no pause the host has 5.8 bit times to fetch the end of the first. A host that runs both engines keeps up at 250 kbit/s; at 500 it must do nothing else.
- **USB answers.** A device must answer within 6.5 bit times and a PC gives up after 16. Answers start 6.3 bit times after a packet if the host needs 0.5 us to check it. A slower host leaves the specification first; the model PC on the simulator still takes answers until its 16 bit times are over.

## On recordings of real devices

`python -m fw.recorded sigrok-dumps` plays logic analyser recordings from the sigrok project into the receivers on the simulator, and compares every frame with what sigrok's own decoders read:

| Bus | Devices | Read | Same as sigrok |
| --- | --- | --- | --- |
| CAN, 125 kbit/s | a CAN controller board | 442 frames in 6 recordings | all |
| Low-speed USB | a keyboard, a mouse, a thermometer, one unnamed device | 6,317 packets in 15 recordings | all |
| RC-5 | a remote control | 56 frames in 4 recordings | all but one |
| EM4100 | ten RFID cards | 98 repetitions in 10 recordings | all, and one that sigrok misses |
| DALI | a lighting controller and a ballast | 27 bytes in 1 recording | all |

The one difference is a frame of the remote control with pulses of noise in it. Sigrok refuses it, and the chip reads a wrong key, because RC-5 has no checksum: act on a key only after two equal frames. Recordings with fewer than 4 samples per bit are left out (6 of 42). One recording changed a program: the USB receiver did not give up on a line that was idle from the start.

## Where the limits come from

The timing limits come from the WS2812B and DS18B20 datasheets. DShot has no published tolerance, so its model allows 5% of a bit time around the nominal widths. The Wiegand limits are those that card-reader documents quote from SIA AC-01, and the PS/2 limits are the commonly published ones; neither was checked against the original standard. The CAN and USB models follow the published specifications (CAN 2.0; USB 2.0, chapters 7 to 9), the debug ports IEEE 1149.1 and ARM's ADIv5. RC-5 has no published tolerance that we know of; its contract allows 1%.

## What they show about the instruction set

- **`OUT pin, OSR @T+d` is most of a pulse-width protocol.** WS2812 and DShot differ only in the steps between three edges.
- **`~OSR` makes a two-wire protocol cheap.** One data bit goes out on one line and its complement on the other, so Wiegand needs no branch per bit.
- **Two engines can share a line by taking turns.** 1-Wire resets and I2C target reads both need more than 32 words, and each fits as a second program on the same pins.
- **32 words is the size of a step, not of a protocol.** The host can change an engine's program while the bus is idle and the other engine carries on. One engine runs a whole 1-Wire master, 55 words in three programs, finds every thermometer on the wire and reads each, while the other sends the results over UART (`docs/host-interface.md`, "Changing the program"). It works where the bus lets the master pause, as 1-Wire does between slots; it would not work inside a frame.
- **WAIT with a time limit is what a stuffed code needs.** CAN and USB receivers ask at every bit "an edge before the next sample point, or not?", and the edge sets T again. No separate clock recovery is written anywhere.
- **Two engines can be two halves of one device.** In the USB device one receives and the other sends on the same two lines, and a shared flag keeps the receiver from hearing the chip's own packets.
- **An engine can also be the fault.** `glitch.s`, 6 words, puts one short pulse into the other engine's traffic, and Watch catches it.
- **Every bus that the Ear names now has firmware.** For CAN, USB and Manchester it came last, and it did not need a change to the hardware.
- **The Ear can learn a bus it was not built for.** `python -m shruti teach` retrained it on recordings of `ws2812.s`, and the finished RTL then names WS2812 on its class pins, confidently, while one of its own engines sends it (`ear/README.md`).

## What does not fit, and why

| Protocol | Reason |
| --- | --- |
| Full-speed USB, 12 Mbit/s | 5 cycles per bit at 60 MHz. The UART receiver needs 9, and bit stuffing and CRC would come on top |
| 10BASE-T Ethernet, 10 Mbit/s | 3 cycles per half bit: about one instruction per edge once data is fetched. It needs a hardware serializer |

An earlier version of this table also had low-speed USB and CAN, as estimates from the size of other programs. Both were wrong. What we had missed is that the CRC does not have to fit the engine: it has no deadline in cycles, so the host can do it.

Not written: commands from the PC to a PS/2 device, DShot telemetry replies, the carrier of an infrared sender, CAN error frames, USB host.
