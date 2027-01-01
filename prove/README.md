# prove: protocol contracts and the prover

`python -m shruti prove <program.s>` symbolically executes the program with the bit period P, the data bytes and their arrival times left symbolic, and asks Z3 whether the contract beside the program (`<program>.contract.yaml`) can be violated. The design is in `DESIGN.md`.

```
$ python -m shruti prove fw/uart_tx.s --min-P
fw/uart_tx.s against fw/uart_tx.contract.yaml:
PROVED for P in 8..65535, all data bytes and arrival times (0.5 s)
PROVED for any number of frames, P in 8..65535, all data bytes and arrival times (0.2 s): base case and induction step hold
smallest P for which the contract holds: 3
```

- **Any number of frames:** a contract can name a loop head and an invariant that holds there (`induction:` in `fw/uart_tx.contract.yaml`). The prover then checks two things.
  - **Base case:** from reset, the first frame is correct and the loop head is reached in a state satisfying the invariant.
  - **Induction step:** from any state satisfying the invariant, with the shift directions, X, Y and pin modes the base case ended with, one more byte gives a correct frame, leaves the previous stop bit alone, and returns to the loop head satisfying the invariant again.
  - Together these cover every frame of an unbounded stream.
  - Each check first confirms that its assumptions are satisfiable, so a contradictory invariant cannot prove anything.

- **Counterexamples:** the prover re-runs every counterexample on the concrete ISS and prints the ISS's own pin trace, the violated obligation and the first mismatching cycle. A counterexample never depends on trusting the symbolic executor.
- **Drawn as waveforms:** a refused program is shown as what the contract wants above what the program did, one column per P/8 cycles (`~` high, `_` low). Drawings of chosen broken programs are kept in `prove/tests/expect/` and compared by the tests.

```
ws2812.s, P = 16, word 0xA5
broken: a bit is low for P, not 2P
contract violated

cycle 0, 2 cycles per column
B1 want .__/~~~~~~~~~~~~~~~\_______________/~~~~~~~\____________________
B1 got  ___/~~~~~~~~~~~~~~~\_______/~~~~~~~\_______________/~~~~~~~~~~~~
                                   ^ cycle 54: want 0, got 1
```

- **Several lines, longer words, samples:** a contract can cover more than one line (Wiegand, PS/2), words of up to 16 bits (DShot), and the cycles at which the program must read a line, with the bits returned in order (1-Wire). The format is described at the top of `prove/contract.py`.
- **Obligations:** every contract requires LATE never set, and the executor also checks that T stays within 2^23 cycles of the counter, so unbounded time arithmetic matches the 24-bit hardware.
- **UART receiver:** `fw/uart_rx.contract.yaml` (kind `receiver`) proves the UART receiver against a symbolic 8N1 peer for any number of frames and P = 16..65,535, in about 0.2 s. The proof is by induction over the loop head. Each edge may be P/5 out of place, and the next start edge may come early by as much, which covers a peer that never pauses with a clock up to 1.9% off (at 115,200 baud and 60 MHz). With edges in place it holds from P = 9 and fails at P = 8, matching the ISS limit.
- **SPI master:** `fw/spi_master.contract.yaml` (kind `spi_master`) proves the SPI master's timing and data in both directions for any number of bytes, against a slave that answers 1 or 2 cycles after each edge, for P = 5..65,535, in each of SPI modes 0-3 (the contract lists the modes; each is proved on the program assembled with its CPOL and CPHA), in about 1 s per mode. MISO samples are left symbolic during execution and tied to a slave model built from the program's own CS and SCK events. `prove/spi.py` lists the invariant.
- **Inputs and branches:** the executor forks on branches that depend on symbolic inputs (WAIT, JMP on a pin), keeps only paths whose condition is satisfiable, and can take input waveforms with symbolic edge times and levels. `run()` handles single-path programs; `paths()` returns every feasible path.
- **Trust:** `prove/tests` checks the symbolic executor against the ISS on the UART program and five broken variants with random concrete values.

- **SPI bursts:** the same SPI contract with `burst: [0, 1]` also proves the BURST = 1 build, where the host sends each byte with the level CS takes after it. That level is symbolic too, so one proof covers every way of grouping bytes into selects. About 1 s per mode.
- **I2C master, any transaction:** `fw/i2c_master_rw.contract.yaml` (kind `i2c_steps`) proves `i2c_master_rw.s` by induction over bus steps. One step, a clock or a START/STOP edge, starts from any state that satisfies the invariant and returns to one that does, against a target that sends any data and stretches the clock by up to 35 ms. So every sequence of writes, reads and repeated STARTs is covered, for P = 65..65,535 in both speed grades, in under a second each. `prove/i2c_steps.py` lists the invariant and what a step guarantees. The host's choice of steps is not checked: `fw.host.i2c_steps` builds legal transactions, and the bus tests check it.
- **Builds:** a contract can carry `defines:`, so one program can have a contract per build (`ws2812.contract.yaml`, `ws2812_old.contract.yaml`; pass the second with `--contract`).
- **I2C master, writes only:** `fw/i2c_master.contract.yaml` (kind `i2c_master`) proves any number of write transactions of any length against a symbolic slave, for P = 65..65,535 in both speed grades: SCL high (and the START hold) at least P in the standard build and at least P/2 in the fast build (`FAST = 1`), each in under a second. The program is cut at four labels, so that each piece is one clock of the bus or a START or STOP, and each piece starts and ends in the invariant (`prove/i2c_clocks.py`).
  - The slave ACKs or NACKs each byte, moves SDA at any time up to 5 cycles before SCL is released, and may hold SCL low for up to 35 ms in every clock. The host may queue a byte at any time.
  - Both lines are open-drain. Each pad is the wired-AND of the program's own drives and the slave, and is rebuilt from the program's events whenever the program reads the line.
  - What is proved: the START; SCL low and high phases, stretching included; SDA stable and correct while SCL is high; the ACK/NACK handling; the STOP; the NACK flag; and the bus-free time of at least P before the next START.
- **When a proof fails:** for these three kinds the prover then runs the few bytes that the contract lists, from reset (`prove/reactive.py`, `spi.py`, `i2c.py`). If the fault shows there it prints that run as the counterexample. If not, it says "NOT PROVED for any number" and names the check that failed. That is a refusal, not a proof that the program is wrong.

- **Loading only what is proved:** `python -m shruti load fw/uart_tx.s --P 434` proves the program and prints the SPI writes that load it, or refuses: no contract, a build the contract does not cover, a P outside the proved range, or a counterexample.
- **Choosing P from the device's limits:** a contract can list the real part's limits in microseconds (`device:`). `python -m shruti solve fw/ws2812.s --mhz 60` finds every P in the proved range that meets them (18..20 there) and picks one, or prints the limits that contradict each other. The tests check both ends of each range, and the next P on either side, against the device models in `fw/peers.py`. `shruti load --mhz 60` uses the same answer.

- **SPI slave:** `fw/spi_slave.contract.yaml` (kind `spi_slave`). Here the master is what is symbolic: every CS and SCK edge has its own time, limited only by the smallest gaps in the contract (SCK phases of 4 cycles, 9 between selects), and MOSI may be anything except in the cycle of its sampling edge. Proved in all four modes for any number of selects, by induction: a select whose reply is queued in time is answered, with every MISO bit right from the sampling edge to the next shifting edge, and any other select is ignored from start to end. Each limit is needed: one cycle less gives a counterexample that the ISS confirms. A master that stops in the middle of a byte is outside the contract; the slave then waits for the rest with MISO still driven. About 15 s per mode.

- **I2C target:** `fw/i2c_target.contract.yaml` (kind `i2c_target`) covers any number of transactions of any length, with STOPs and repeated STARTs. Every edge of the master has its own time, SDA may be anything while SCL is low, and the host answers at any time. The program polls both lines for as long as the master holds SCL high, so there is no single loop head to start an induction from. The proof cuts the program at five labels instead (`prove/cuts.py`) and shows that from each one, whatever the master does next, the next is reached with its invariant intact and with the right bytes, flags, holds and answers on the way. About 2 s.
- **Reads from the I2C target:** `fw/i2c_target_read.contract.yaml` (kind `i2c_target_read`) covers the program that sends, while `i2c_target.s` has the same two pins on the other engine. It assumes what that program's contract guarantees and proves in return that the two never hold a line at the same time. About 10 s. That the two contracts add up to a working target is an argument on paper, checked by running both programs together on the ISS under random masters and hosts (`run_pair`), not by a proof of the pair.

- **JTAG, SWD and RC-5:** `fw/jtag.contract.yaml`, `fw/swd.contract.yaml` and `fw/rc5_tx.contract.yaml`, each for any number of words. Three things in the format came with them. A line may rest at the level of its last data bit (`follows`). A contract can say when a pin must be let go (`released`), which is what keeps an SWD master and its target from driving against each other. And it can say what the bits of a word handed to the host mean (`returns`).

**How far each proof reaches.** All 19 contracts hold for any number of bytes, frames or transactions.

Not proved: the PS/2 device when the PC takes the clock, and the CAN, USB and Manchester programs, which are tested. The receivers among them use WAIT with a time limit, which the symbolic executor does not support.

Tests: `python -m pytest prove`.
