# Teach the chip a new protocol

The hardware is fixed; a protocol is a text file of at most 32 instructions. This page writes one, looks at it, proves it and loads it, with nothing but Python 3.11 and `pip install -r requirements.txt`. To try your own, copy the two files of the example and change them.

The example is RC-5, the code of many infrared remote controls. A frame is 14 bits of Manchester code: a 1 is a rise in the middle of the bit, a 0 a fall, and half a bit lasts 889 us.

`fw/tests/test_new_protocol_page.py` runs every command below and compares the answers.

## 1. Write it

`fw/rc5_tx.s`, without its comments at the top:

```
        SET   tx, 0
        SHIFT out, msb, 14
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3): never before the last frame has ended
bit:    OUT   tx, ~OSR @T+0      ; first half: the complement (the bit stays in the OSR)
        ADDT  P
        OUT   tx, OSR @T+0       ; second half: the bit
        ADDT  P
        JMP   !OSRE, bit
        OUT   tx, 0 @T+0         ; rest low, for half a bit at least
        ADDT  P
        JMP   top
```

Four ideas carry most programs:

- **T is a moment, not a delay.** `OUT tx, 1 @T+0` books an edge for the cycle T and the program runs on. `ADDT P` moves T by one step of the protocol, so no path through the code needs padding.
- **P is set by the host.** One program serves every speed.
- **Two edges can be booked at a time.** A third `OUT` waits until one of them has happened, which is what keeps the loop in step with the line.
- **To receive, let an edge set T.** `WAIT rx, fall` puts T on the edge itself; samples are then taken at `@T+n`. `fw/manchester_rx.s` is the other half of this example.

The whole instruction set is in [isa/isa.yaml](../isa/isa.yaml), and as a table in the [spec](architecture-spec.md#event-native-datapath-and-isa).

## 2. Look at it

Key 1 of a video recorder's remote is the word `0x3141`, low byte first. Each column is half of P; `~` is high and `_` low.

```
$ python -m shruti run fw/rc5_tx.s --P 533 --tx "0x41 0x31"
cycle 0, 266 cycles per column
B1 __/~\_/~~~\_/~\_/~\___/~~~\___/~~~\_/~\_/~\_/~\_/~\___/~\_______
engine 0: fw/rc5_tx.s, 12 words, sent the host nothing
```

`--vcd key.vcd` writes the waveform for GTKWave or PulseView. The other engine can listen at the same time, over a wire from B1 to B2:

```
$ python -m shruti run fw/rc5_tx.s --P 533 --tx "0x41 0x31" --with fw/manchester_rx.s --wire B1:B2 -D QUIET=10
cycle 0, 266 cycles per column
B1 __/~\_/~~~\_/~\_/~\___/~~~\___/~~~\_/~\_/~\_/~\_/~\___/~\_______
B2 __/~\_/~~~\_/~\_/~\___/~~~\___/~~~\_/~\_/~\_/~\_/~\___/~\_______
engine 0: fw/rc5_tx.s, 12 words, sent the host nothing
engine 1: fw/manchester_rx.s, 11 words, sent the host 0x75 0xF0
```

`fw.host.rc5_command([0x75, 0xF0])` turns the bytes back into address 5, command 1.

## 3. Say what it must do, and prove it

`fw/rc5_tx.contract.yaml` holds the protocol's rules. This is its core: the level of the line in every half bit, as a formula in P and the word `d`, measured from the first rise.

```
      waveform:
        - {from: 0, to: "P", level: 1}
        - {from: "(2*k-1)*P", to: "2*k*P", level: "~d[13-k]", k: "1..13"}
        - {from: "2*k*P", to: "(2*k+1)*P", level: "d[13-k]", k: "1..13"}
```

```
$ python -m shruti prove fw/rc5_tx.s
fw/rc5_tx.s against fw/rc5_tx.contract.yaml:
PROVED for P in 4..65535, all data bytes and arrival times (2.90 s)
PROVED for any number of frames, P in 4..65535, all data bytes and arrival times (1.19 s): base case and induction step hold
```

Now break it. Change the line `OUT tx, 0 @T+0 ; rest low` to a 1, as if the line rested high. Every frame still looks right on its own, but the solver finds the case where it is not:

```
  violated: waveform
  first mismatch on the ISS: cycle 119, expected 0, pin is 1
  cycle 75, 1 cycle per column
  B1 want ~~~~\___/~~~\___/~~~\___/~~~\___/~~~\___/~~~\_______/~~~\___/~~~
  B1 got  ~~~~\___/~~~\___/~~~\___/~~~\___/~~~\___/~~~~~~~\___/~~~\___/~~~
                                                      ^ cycle 119: want 0, got 1
```

The format of a contract is described at the top of [prove/contract.py](../prove/contract.py). A program can also run without one: everything in step 2 and the RTL tests work, and only `load` refuses it.

## 4. Load it

The contract also has the limits of the real device in microseconds, so the tool can choose P for your clock. It proves the program again, then prints the host's SPI writes: a write command, an address and the data.

```
$ python -m shruti load fw/rc5_tx.s --mhz 60
P = 53340 at 60 MHz (52800..53880 meet every limit)
  half a bit: 880 to 898 us; it is 889.000
PROVED for any number of frames, P in 4..65535, all data bytes and arrival times (1.59 s): base case and induction step hold
00 80 00
00 00 40 90 A0 65 01 80 03 48 C0 21 00 50 80 21 00 50 84 A0 00 21 00 50 02 A0 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
00 82 5C D0
00 84 07 07
start with: 00 80 01
```

Any SPI master can send these lines, one chip select each. With `--out rc5.json` they go to a file that the host software takes as it is:

```python
import json, boards, shruti_host                   # on the demo board, see host/README.md
chip = shruti_host.Shruti(boards.demo_board())
chip.send(json.load(open("rc5.json")))
chip.start(0b01)
chip.put([0x41, 0x31])                             # key 1
```

## 5. Run it on the hardware's own Verilog

`test/test_buses.py::rc5_from_one_engine_to_the_other` loads both programs into the RTL over SPI, sends three keys from one engine to the other and, if `sigrok-cli` is installed, has its RC-5 decoder read the pin. It is a short test to copy.

```
cd test && make COCOTB_TEST_MODULES=test_buses COCOTB_TEST_FILTER=rc5
```

## What to start from

| Your protocol | Start from |
| --- | --- |
| a clocked bus you drive | `jtag.s` (16 words), `spi_master.s` |
| a clocked bus somebody else drives | `spi_slave.s`, `i2c_target.s` |
| a line with its own bit clock, sending | `uart_tx.s` (12), `rc5_tx.s` (12) |
| the same, receiving | `uart_rx.s` (17), `manchester_rx.s` (11), `can_rx.s` (32, with bit stuffing) |
| bits as pulse widths | `ws2812.s` (13), `dshot.s` (17) |
| a line that both ends pull low | `onewire.s` (18), `ps2_device.s` (22) |
| two lines that carry one signal | `usb_ls_tx.s` (32), `usb_ls_rx.s` (23), `wiegand.s` (15) |
| a line that changes direction | `swd.s` (26) |

If 32 words are too few, split the work between the two engines (they share four flags), or let the host change an engine's program between frames: `docs/host-interface.md`, "Changing the program".
