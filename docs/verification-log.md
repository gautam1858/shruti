# Verification log

The submission's verification report is built from this log: every defect found, where it was, and which method found it. Deliberately planted bugs (mutation tests) are counted separately; they measure how sharp a method is, not what it found. Started 23 Sep 2026.

## Bugs found, by method

| Method | Spec / ISA | ISS | Firmware | RTL | Flow | Total |
| --- | --- | --- | --- | --- | --- | --- |
| ISA review against the spec (docs/isa-decisions.md) | 18 | | | | | 18 |
| Firmware run on the ISS against peer models | 1 | | 5 | | | 6 |
| ISS self-checks (event-skipping vs every-cycle mode, logging) | | 3 | | | | 3 |
| Prover (Z3) | | | 0 | | | 0 |
| RTL vs ISS differential (cocotb) | | | | 0 | | 0 |
| Ear RTL vs the Python reference (cocotb) | 1 | | | 1 | | 2 |
| Watch reference, its own unit tests (before the RTL) | 1 | | | | | 1 |
| Watch RTL vs the Python reference (cocotb) | | | | 0 | | 0 |
| Building and measuring (synthesis, timing, datasheets) | 4 | | 1 | 1 | | 6 |
| Proving new firmware (WS2812, SPI bursts), 27 Dec | | | | | 2 | 2 |
| Proof verdicts against random runs on the ISS (SPI slave, I2C target), 27 Dec: holes in the proofs, the contracts and the random runs | | | | | 5 | 5 |
| Moving the core clock from 50 to 60 MHz, 28 Dec | | | 1 | | 1 | 2 |
| Receivers played recordings of real devices, 30 Dec | | | 1 | | 1 | 2 |
| Gate-level simulation (CI, and locally on the Yosys netlist) | | | | 1 | 1 | 2 |
| Formal properties of the Event Machine (SymbiYosys, 8 Oct) | | | | 0 | | 0 |
| Audit of README, spec and datasheet claims against the evidence (5-8 Oct) | 10 | | | | | 10 |

The two zeros are real results. The prover has proved every shipped program and has only rejected variants broken on purpose. The Event Machine RTL matched the ISS the first time the differential test ran; the failures on the way were in the test harness. The Ear RTL did not: its first version passed every class-level test but divided by the wrong length, which only the feature readback caught (below). Both methods are sharp, going by the mutation results below, so the zeros say the ISS-level work before them was careful, not that the methods are blind. The formal zero is the third of its kind: the 27 Event Machine properties held on the existing RTL the first time they closed, and 31 planted bugs show they are not blind (below).

## Entries

Spec / ISA
- ISA v1.0 against the spec: 18 disagreements, among them a WAIT timeout register that did not exist, an undefined T after a timeout, an ADDT range too short for 9600 baud at 50 MHz, and a UART example that was late by construction (`ADDT 0, now` then `OUT @T+0`; now an ISS regression test). All resolved in ISA v1.1 (docs/isa-decisions.md).
- ISS: the v1.0 claim that UART, SPI and I2C each fit in 12 words held only for UART transmit (measured: RX 17, SPI master 19, I2C master 32).
- Building: host SPI at core clock / 4 is not reachable by a slave that synchronises SCK into the core clock; the RTL and spec now say / 8.
- Measuring: the SRAM rule assumed one single-port macro could serve two EMs, the Ear and the recorder at once (spec section 8).
- Measuring: the die is 0.92 mm2, not 0.7, and the cell budget of 1,000 cells per tile is about half what it holds (spec section 8).
- Measuring: the per-block cell estimates were about 65% low (program memory 2,921 cells, estimate 1,600).
- Place and route: the first Event Machine RTL missed 50 MHz at the slow corner by 5.0 ns, then by 2.3 ns; closed on the third run (spec section 8). Counted here as a design finding, not a functional bug.
- Place and route with the Ear: the slow corner failed only on paths from the rst_n pin into the Event Machine's operand negator. The first fix missed the real cause, which the synthesised netlist showed: a reset term in the select of a multiplexer that synthesis had placed in front of a shared subtractor. Found by reading the timing report and tracing the cells back to RTL names; the check that confirmed the fix is a longest-path count from rst_n over the netlist (22 cell levels before, 8 after). A design finding, not a functional bug.
- Place and route, third run: the remaining slow-corner paths came from synthesis merging each Event Machine's two program-memory reads into one port (and two shifters into one), reported in the Yosys log by its resource-sharing pass. Found by mapping the post-route timing report's cells back to the synthesis netlist and seeing the RX register depend on the program memory, which the RTL does not do. The carry-free comparators that replaced the negated operand were mutation-tested (a wrong carry term at bit 1 of the "one cycle away" test, and a dropped bit in the "now" test): the RTL-vs-ISS differential test catches both. A design finding, not a functional bug.

Docs (audit of the claims against the evidence, 5 Oct; fixed 8 Oct)
- SymbiYosys properties on the scheduler, capture and FIFOs were described as part of the verification; none existed. 27 Event Machine properties now do; capture is still planned.
- "The RTL is tied to the ISS by bounded formal equivalence": not built; the link is differential testing plus the properties.
- `shruti load` "refuses an unproven program", and `shruti teach`: neither command exists yet (both do since 27 Dec).
- An FPGA prototype "proven against" real devices, with a badge for a workflow that never ran: no FPGA build exists.
- The Ear "flags traffic it does not recognise": the out-of-distribution flag misses foreign and held-out traffic (ear/REPORT.md).
- "A 9600-baud UART and a 1-Mbaud UART produce the same interval histogram": true of the features, but at 9,600 baud a window holds about 6 edges and is gated.
- "A red team whose bug yield is measured": planned, not measured (since dropped from the plan).
- "Every protocol program ships with a machine-checked proof": the SPI slave does not have one (it has since 27 Dec).
- Stale numbers: ~10,900 cells estimated (27,789 synthesised), 28% utilisation (68.6%), and "Next: the Ear" after the Ear was built.
- "Firmware library with cocotb tests against bus models": the firmware is tested on the ISS against peer models; only UART transmit runs on the RTL.

Ear evaluation beyond the test set (ear/evaluate.py, 8 Oct). Design findings, not bugs; ear/REPORT.md has the numbers.
- Slow buses get no answer: a window closes after 65,536 cycles, so UARTs at 19,200 baud and slower are gated on 96-100% of windows. Found by counting the windows dataset.build drops.
- Fast UARTs are classified CAN on 84-95% of answered windows from 115,200 baud up; a float network on the same features reaches 83% UART recall against the integer model's 19%, so this is training, not features.
- The out-of-distribution flag misses foreign signals and held-out classes; the prototype-distance alternative flags 15% of held-out JTAG/SWD at 5% false alarms. The confident flag is the signal to trust, though it fires on 6% of WS2812 windows when the unused pins idle low and on 43% of held-out JTAG/SWD (as SPI).

Ear training (Phase B, Nov 2026). Design findings, not bugs; ear/REPORT.md has the numbers.
- Gradient training underfit: the ternary integer models reached only 84-90% on their own training data, against 97.8% for a float network of the same size. Found by comparing training and test accuracy; fixed by an exact search on the integer model (ear/train.py, refine).
- Model selection was noise: with 60 UART validation windows, the restart picked by validation accuracy had 19% UART recall while others reached 82%. Fixed by 400 captures per class and selection on balanced validation accuracy.
- The more accurate model stopped abstaining on foreign traffic: confident on 95-100% of PWM and random-edge windows and 60-68% of held-out PS/2 and JTAG/SWD, where the first model abstained. Found by ear/evaluate.py's probes. Training against foreign windows cost too much accuracy; MARGIN is now calibrated against them instead. Left open: a 20 kHz PWM is still confidently called CAN, and at the shipped MARGIN UART, CAN and USB-LS are never confident.
- One margin for every class was set by the classes with the most confident mistakes, and USB-LS, CAN and UART paid for it. Per-class margins (EAR_MARGIN_K) were tried in Python on the shipped weights before any RTL: confident test windows went from 21% to 58% at 99.9% right. Found afterwards, when training reported the foreign rate on the confident bit alone (the experiment had also required the floor): held-out foreign windows are confident 10.5% of the time against the 5% the margins were fitted to, because eight margins overfit a budget of 30 calibration windows. Left open: CAN, which a 20 kHz PWM out-scores, and UART across the swept baud rates.

Moving from 50 to 60 MHz (28 Dec). The Verilog is unchanged; what had to change is what a host loads.
- `uart_tx.s` and `uart_rx.s`, SLOW build: 300 baud in three steps per bit needs P = 66,667 at 60 MHz, and P is a 16-bit register. Found by recomputing every P value for the new clock. Four steps per bit give P = 50,000; the programs grow to 21 and 24 words.
- The Ear's weights belong to one clock. The histograms do not depend on speed, but two features are the shortest and longest interval themselves, in quarter octaves, and CAN's four bit rates land on another quarter at 60 MHz. With the 50 MHz weights CAN fell from 90% of windows right to 18%, called UART; the other classes moved by a few points. Found by scoring the shipped weights on the same buses at both clocks, before any layout was committed to. The simulator had its speeds in cycles, so it could not have shown this; they are now in real time (at 50 MHz the traffic, and the weights trained on it, are bit for bit what they were), and `ear/tests/test_protosim.py` fails if the layout, the datasheet, the test bench, the simulator and the weights are not all for one clock.
- Found on the way, and older than the move: the Ear knows CAN only at the four rates in its training, not by its shape. At 50, 100, 200 and 800 kbit/s it says UART, and with the first 60 MHz weights it was confident of that on 11-23% of windows. Training on eight rates fixed the naming but cost UART 13 points of recall. The margins are now calibrated against CAN at rates outside the training too, which brings confident mistakes there to 0.4%; the missed name stays, and is listed under Known limitations.
- What the new weights do worse: SPI is confident on 1-38% of its windows (84-97% before), because random edges on four pins are called SPI and its margin has to be 185; and the held-out check, a model trained without JTAG/SWD and PS/2, is confident on 56% and 16% of their windows (3% and 0% before). What they do better: a 20 kHz PWM is no longer confident (100% before, as CAN), and UART is confident at every swept rate (0% before).

Fourteen bugs planted one at a time in this change (the old clock in `info.yaml`, the layout and the test bench, the clock ignored or not put back in the Ear's code, four speeds put back in cycles, five in the new margin rule and its data): the first version of the tests caught 12. The I2C data hold time in cycles and a margin rule that counted every class's windows got through, and two tests were tightened.

Flow (local tools, Phase B)
- Icarus Verilog 12 does not drive the delayed signals of the CMOS5L flip-flop models' timing checks, so in a local gate-level run every flip-flop stays unknown and every test fails. A local copy of the models with those signals assigned from their pins runs the Event Machine tests, but the gate-level Ear tests did not finish in this container; Phase B's gate-level evidence is CI's gl_test on the routed netlist.

Watch on the routed netlist (CI gl_test, commit a451cee)
- `watch_matches_reference` failed at gate level, not because the netlist disagreed with the reference (it matched on every check) but because at gate level the test runs one random case, and that case never froze the recorder, which the test requires. Fixed with a fifth case that always freezes (trigger-in, every pin recorded, POST 3), which is the one gate level runs; the four random cases are unchanged and still catch their planted bugs.

Watch (found while writing the reference, Phase C)
- A host trigger cleared itself: CTRL's TRIG bit and its clear of TRIGGERED landed in the same write, and the write won. Found by the model's own unit test of the host trigger, before any RTL. A CTRL write with TRIG set now only triggers (watch/SPEC.md).

Firmware (all found by running on the ISS against a peer model)
- SPI master: two OUTs scheduled at the same T set LATE; fixed with `ADDT 3, now`.
- I2C master: level WAITs on SCL matched a stale level after clock stretching; fixed with edge waits. The prover now rejects the level-wait variant as well.
- SPI slave: `OUT miso @T+1` was late; fixed with `@T+2`, with the measured limits in the spec.
- SPI slave: `WAIT cs, rise` missed a deselect that came before the program reached it, and the slave then lost the next byte. Found when the CPHA = 1 build ran against the master model with 3-cycle SCK phases; fixed with a level wait (`WAIT cs, high`) in every mode (10 Oct).

ISS
- Host TX bytes were ordered by value instead of arrival cycle.
- HALT was missing from the execution log.
- The end-of-run T_PASSED differed between event-skipping and every-cycle modes.

Ear RTL (found by reading all 72 features back over SPI, window by window, against ear/features.py)
- The time-high dividers divided by the window length plus one. The window-length counter also ticked in the closing cycle, and the divider then added one more. The quotient usually floors to the same value, so every class-level test passed. A window with a pin high for exactly half its length gave 31 instead of 32.

Ear RTL (found by gate-level simulation of the Yosys netlist, before any push)
- The multiply-stage counters had no reset. RTL simulation passed, but at gate level the feature counter stayed unknown (X) through the first inference, and the class outputs went X. They are now reset. A side-by-side RTL-versus-netlist testbench then matched cycle for cycle over five windows.

Spec (found while building the Ear)
- ear/SPEC.md said one serial divider, 6 cycles per pin, fits in the 648-cycle inference. It does not: the canonical sort needs every fraction before the first multiply. The RTL uses four dividers in parallel, and ear/SPEC.md now says so.

Firmware
- The first WS2812 driver held a 0 high for 0.40 us, right for the original part's datasheet and outside the current one's (0.38 us at most). Found by reading both datasheets. No waveform meets both: a 1 is low for at most 0.55 us on the original part and at least 0.58 us on the current one. The program now has two builds, each with its own contract, and a test checks that each fails the other part's limits.

- The first PS/2 device program set its data up for 25.04 us at the slowest clock, over the 25 us limit by two cycles. Found by the PC model in `fw/peers.py`. Data now changes 4 cycles later.
- Two mistakes in drafts, corrected before any test and not counted: the PS/2 program treated a PC that takes the clock right after a byte, as most do, as a failed frame, so that key would have been sent twice; and the engine sending I2C read data drove a bit at the cycle the other engine released the line, which would have lost it.

Prover (counted under Flow, as tooling)
- The induction step started from reset defaults for the shift direction, X, Y and the pin modes, not from the values the program has at its loop head. It rejected the correct WS2812 driver, the first MSB-first program proved this way. UART transmit was unaffected: it shifts LSB first, the default. The step now starts from the state the base case reaches and must return to it.
- The ISS replay of an SPI counterexample did not measure the gap between bytes, so it reported a program that broke only that rule as correct. It now checks every SCK and CS gap. The contract's rule was also too strict for bursts: it asked for the gap even when CS stays low and nothing is visible on the pins.

Flow
- The CMOS5L template's gate-level Makefile leaves out `sg13cmos5l_udp.v`, where the PDK keeps the flip-flop primitives, so every gate-level test failed to elaborate. Fixed in test/Makefile. The upstream template has the same omission.
- The move to the template's `ttihp27a` action (Phase B, 8x4) changed synthesis with no change to the design. That action installs LibreLane 3.1.0.dev4, which makes `DELAY 4` the default `SYNTH_STRATEGY`, where 3.1.0.dev3 had `AREA 0`. The same RTL synthesised to 44,393 cells instead of 27,789. Found by comparing the run's resolved configuration with the variable defaults of the two LibreLane releases. The new PDK revision also drops the multiplexer map files, but neither release reads those variables. src/config.json now sets `AREA 0`; its GDS run (commit f45ddf0, with the prescaler and class pins in) synthesised 32,802 cells, and placed 620,146 um2 of standard cells, 51.3% of the 8x4 core, against 734,901 um2 and 60.8% under `DELAY 4` (commit 5098c3e). The slow-corner setup slack fell from +8.23 ns to +5.20 ns, still above the +4.0 ns target; typical +9.22, fast +11.53, worst hold +0.10 ns; DRC, antenna and LVS clean.

## Mutation tests: planted bugs

RTL (src/shruti_em.v), each planted alone, against the cocotb suite:

| Planted bug | Caught by |
| --- | --- |
| Slot priority order reversed | random differential (pin trace) |
| OUT due next cycle armed as a slot instead of driven | random differential (registers) |
| WAIT timeout ignored in its first cycle | random differential (registers) |
| JMP TO does not clear TO | random differential (registers) |
| IN at a past time blocks instead of sampling | random differential (registers) |
| Open-drain mode taken from the old PIN_MODE | random differential (pin trace) |
| SYNC wait does not clear the flag | random differential (SYNC flags) |
| ISR ignores MSB-first order | random differential (registers) |
| TX FIFO refuses a write in the cycle of a pull | directed test (tx_fifo_write_in_the_cycle_of_a_pull) |
| Two-byte RX push writes the wrong slot on wrap | directed test (rx_fifo_two_byte_push_wraps) |
| ADDT now: keep T only if strictly later | not caught: equivalent (when equal, both branches give the same T) |

The two FIFO bugs were first missed by the random test, which is why the directed tests exist.

Timing restructure of the EM (registered operand, carry-select future test, delayed RX byte write), against the same suite:

| Planted bug | Caught by |
| --- | --- |
| Operand of the next word decoded with the old P (SET P then ADDT P) | random differential (T) |
| "Due next cycle" compared against the wrong register | random differential (registers) |
| Carry-select sign ignores the low half's carry | random differential (LATE) |
| Pending RX byte not forwarded to a host read | directed test (rx_fifo_read_in_the_cycle_after_a_push) |

The forwarding bug passed every random case: no random host read lands in the one cycle that matters, which is why that directed test exists.

Ear RTL (src/shruti_ear.v), against the `ear_` tests:

| Planted bug | Caught by |
| --- | --- |
| Histogram merge drops bin 7 - s | window-by-window features |
| Suffix-sum index off by one | window-by-window features |
| Histogram shift keeps bin j = s | HOLD readback |
| Near window 3 cycles instead of 4 | class-level (random weights) |
| In-burst limit 7 half-octaves instead of 6 | HOLD readback |
| Longest interval not restarted after a large drop | class-level (random weights) |
| hi counts ignore a same-cycle change of a | class-level (random weights) |
| Argmax prefers the later class on a tie | class-level, and the delayed window |
| Rank tie broken by the higher pin number | window-by-window ("delayed": equal keys, asymmetric pairs) |
| Divider compares with > instead of >= | window-by-window (high time L / 2) |
| Divisor one less, and one more, than the length | window-by-window (tuned high times) |
| Pause one cycle short | class-level (result timing) |

Restructured Ear pause (radix-4 dividers, fetch stage, argmax stage):

| Planted bug | Caught by |
| --- | --- |
| Divider never picks digit 3 | class-level (confidence) |
| Divider's 2 x length off by one | class-level |
| Argmax stage prefers the later class on a tie | window-by-window ("delayed") |
| The "pin always high" special case removed | not caught: equivalent (digits 3, 3, 3 already give 63), so the special case was deleted |

The divider and rank mutants passed every class-level test at first. The "delayed" windows, with pin 3's high time tuned to each divider corner, were written to catch them, and on their first run they found the real divisor bug above. Firmware mutations against the prover (level wait, SDA changing with the SCL fall, inverted ACK, an I2C high phase of P/4 in the fast build, the fast shape against the standard contract, broken UART and SPI variants) are in prove/tests.

Formal properties of the Event Machine (verify/mutate.py, 8 Oct): 31 planted bugs in src/shruti_em.v, each run through the bounded check (em.sby, task bmc). All 31 give a counterexample, and each of the 27 properties is the first to fail for at least one of them. The table, with the failing property and the time for each, is in verify/README.md.

I2C target (fw/i2c_target.s, 10 Oct), each bug planted alone against the scenario suite in fw/tests (`target_scenarios`): fast and standard mode, a master with no data hold time, the limits (SCL low 11, high 4), repeated STARTs, a host that answers late (stretching), and joining in the middle of another transaction.

| Planted bug | Caught by |
| --- | --- |
| No SCL recheck after SDA rises during the first clock of a byte | no data hold time (false STOP) |
| No SCL recheck after SDA falls during the first clock of a byte | no data hold time (false repeated START) |
| STOP not flagged | fast mode (SYNC flag 3) |
| Bits taken LSB first | every scenario but the late host |
| Nine bits per byte | every scenario |
| SCL released with the ACK (no setup time) | every scenario (LATE) |
| SDA held 40 cycles into the next bit | the limits (SCL low 11) |
| SCL never held while the host decides | the late host |
| Any SDA fall taken as a START | joining mid-transaction |

The two recheck bugs pass at the usual 8-cycle data hold; only the master with no hold time catches them, which is why that scenario exists.

Class pins (src/shruti_ear.v, Phase B): wiring uo_out[6:4] back to the latest window's class, instead of the last confident one, fails both Ear class tests (`ear_classifies_protocol_traffic_like_the_reference`, `ear_matches_reference_with_random_weights`).

Ear prescaler (src/shruti_ear.v, Phase B), each bug planted alone against the prescaler tests:

| Planted bug | Caught by |
| --- | --- |
| Time-high counted every cycle instead of every tick | prescaler at 4, 16 and 64 against the reference |
| Interval counter counts cycles instead of ticks | prescaler at 4, 16 and 64 against the reference |
| Time limit closes one tick early (no tick condition) | prescaled window closing after 65,536 ticks |
| Prescaler not restarted with the window | prescaler at 4, 16 and 64 against the reference |

Per-class margins (src/shruti_ear.v, Phase C), each bug planted alone. The random-weight test missed the first two: its random margins sit far below the gaps of random weights, so every window is confident whichever margin is used. `ear_per_class_margins_match_reference`, which places each class's margin at a window's own gap, was written to catch them.

| Planted bug | Caught by |
| --- | --- |
| Confidence compared against class 0's margin | per-class margins at the windows' gaps |
| Confidence compared against the margin of the last output computed, not the best class | per-class margins at the windows' gaps |
| gap > margin instead of gap >= margin | per-class margins at the windows' gaps |
| EAR_MARGIN sets only class 0 | margin registers |
| EAR_MARGIN_K writes the wrong class | margin registers |

Watch (src/shruti_watch.v, Phase C), each bug planted alone against the Watch tests. The random co-simulation missed five (marked *): its random guards rarely pass, so matches are few and edge counts on a pin come out even, and its trigger-in and class sources never sit at a steady level before arming. `watch_rules_by_hand` and the re-arm with a steady class in `watch_triggers_on_the_ear` were written to catch them.

| Planted bug | Caught by |
| --- | --- |
| Guard compared against the previous levels | random co-simulation |
| Interval lower bound exclusive | random co-simulation |
| Interval not restarted by a CFG write * | rules by hand (the fall after a CFG write) |
| Rise and fall swapped * | rules by hand (11 falls, 10 rises) |
| PINS ignored | random co-simulation |
| Freezes one entry early | all three |
| The trigger cycle's entry counted in POST | all three |
| Trigger-in on its level, not its rising edge * | rules by hand (held high before arming) |
| Class source on any nonzero class * | Ear sources (re-armed with the class steady) |
| Recorder read newest first | all three |
| COUNT stops at 15 | random co-simulation, Ear sources |
| Disarm leaves FROZEN set | host trigger and re-arm |
| Monitor 1 sets monitor 0's SYNC flag | random co-simulation |
| Hit counter wraps * | rules by hand (300 matches) |
| Triggers again after the first trigger | random co-simulation |

Firmware and proofs added on 27 Dec, each bug planted alone in the program. "Bus tests" are the ISS runs against the peer models (`fw/tests`), "proof" is the contract (`prove/tests`).

| Program | Planted bug | Bus tests | Proof |
| --- | --- | --- | --- |
| `i2c_master_rw.s` | No wait for a stretched clock | caught | caught |
| | LSB first | caught | caught |
| | SCL released early | caught | caught |
| | SDA changes in the same cycle as SCL falls | not caught: a target cannot see it, I2C allows a hold time of 0 | caught |
| | SCL high for half the time | not run | caught |
| | Sample taken after the high phase | not run | caught |
| | Host timing ignored (no `ADDT 3, now`) | not run | caught |
| | SDA driven high, not open-drain | not run | caught |
| | SCL falls for a START | not run | caught |
| `spi_master.s`, BURST = 1 | CS always released, CS never released, CS bit sent as data, stale CS bit, next byte too early | not run | all 5 caught |
| `ws2812.s` | LSB first | caught | caught |
| | Low time too short | caught | caught |
| | Every bit sent as 1 | caught | not run |
| | Next byte may start late (`ADDT 1, now`) | not run | caught |
| `dshot.s` | LSB first; no gap after a frame | caught | caught |
| | Next frame may start late (`ADDT 1, now`) | not run | caught |
| | A 0 high for half a bit | caught | not run |
| `wiegand.s` | LSB first; both lines the same way up; no gap between bits | caught | not run |
| | One line a cycle late; gap 18P, not 19P; a pulse that never ends | not run | caught |
| `ps2_device.s` | MSB first; short clock high | caught | not run |
| | Data 55 cycles late; clock low 4 cycles short; no wait for a free clock | not run | caught |
| | PC taking the clock: tested the wrong way round, not reported, data left low, rest of the frame sent | caught | not covered by the contract |
| `onewire.s` | Bit order in | caught | caught |
| | Bit order out; a 0 held 54 us; no recovery; line read a P late | caught | not run |
| | A 0 held a P short; line read 9 cycles late | not run | caught |
| `onewire.s`, RESET = 1 | Reset pulse too short; presence read too late | caught | caught |
| `spi_slave.s` | LSB first; a bit one cycle late; MOSI read after the edge; seven bits; wrong clock edge | not run | caught |
| | A missed deselect; MISO never released; MISO driven while waiting for CS | not run | caught |
| | Answers without a reply; a late reply cuts into the select in progress | not run | caught |
| `i2c_target_read.s` | Bits inverted, ACK clock not released, data under the other engine's release, NACK taken as ACK, clock not held, LSB first | all 6 caught | see below |

`shruti teach` (27 Dec): 18 bugs planted one at a time in the recording reader, the retraining and the SPI writes that load the Ear. The first version of `ear/tests/test_teach.py` caught 14. It missed windows with too few edges let through, the replaced class still trained, the held-out score taken on training windows, and the sign of a negative floor lost; after four additions it catches all 18. Two mistakes were found by running the taught weights on fresh data and on the RTL: the confidence margins were set on recordings at other bit timings only, so the Ear was never confident at the two fastest (they are now set on the end of every recording trained on, and the report is file by file), and a line that falls just before the first bit spoils the first window (a limit of the features, now in the README).

Changing an engine's program (27 Dec): 15 bugs planted one at a time in the writes, the wait and the checks of `shruti.load.swap`, in the Search ROM code and in the one-slot build of `onewire.s`. All 15 are caught by `fw/tests/test_program_swap.py` or `prove/tests/test_load.py`; two of them made the search run for ever, which the tests now stop. `test/test_protocols.py::one_engine_three_programs` passes on the RTL and, for the first 8 bits of a search, on the routed netlist.

SPI slave contract (27 Dec): the first version claimed that MISO stays released for all of an ignored select and allowed 8 cycles between selects. The proof passed because nothing in it checked the release against the next select. Random selects on the ISS, held to the same contract, showed MISO still driven in the first cycle of the next select with CPHA = 1. The check was added, the proof then failed at 8, and the contract now asks for 9.

I2C target contracts (27 Dec): the first version of the proof passed, and was wrong in two ways, its contract in one and the random master in one. Each was found by changing the program or a limit and comparing the verdict with random masters on the ISS held to the same contract; a change that is proved but breaks on the ISS is a hole.

| Hole | Found by | Fix |
| --- | --- | --- |
| A SYNC flag had a latest time but no earliest: a program that reports a START before there is one was proved | the first `WAIT` removed | flags are checked from both sides |
| The master's ninth clock was assumed to come after everything the target does to SCL, which hid a hold that starts too late | SCL high for 3 cycles instead of 4 | SCL is only assumed not to rise while the target holds it, and a target that never lets go fails |
| The random master never moved SDA in the cycle SCL falls, so the ISS missed bugs that the proof refused | eleven bugs in the polling loops refused but not confirmed | it does so half of the time |
| The first byte to send was assumed to be written after the address's last clock, but the host has the address before that clock falls | a `WAIT scl, rise` removed from `i2c_target_read.s` | the contract lets a quick host write earlier |

After the fixes no change is both proved and broken. Of 162 one-instruction changes to `i2c_target.s` 3 are proved, each a delay changed within the contract's limits, and of 84 to `i2c_target_read.s` 6 are, none of which changes what the bus or the host sees beyond those limits. The rest are refused. The same changes were tried again under looser limits and a slower master, with the same result. Every limit in both contracts is needed: one cycle less, or more for the data setup time, is refused. The receiving program's SCL-low limit is a cycle stricter than the ISS needs.

The three live-peer tests on the RTL (`test/test.py`) were each run once against a broken program: no wait for a stretched clock, CS always released, and a low time an eighth as long. Each failed. So did the two that came later: a UART receiver sampling half a bit early, an SPI slave reading MOSI 12 cycles after the edge, and an I2C master taking a NACK for an ACK. So did the five in `test/test_protocols.py`: LSB first (DShot), no gap (Wiegand), no report of a cut-off frame (PS/2), reversed input bits (1-Wire) and a clock not held (I2C reads).

Real devices for the Ear (29 Dec). Design findings, not bugs; ear/REPORT.md has the numbers.
- The simulated buses were too tidy. On recordings of real devices from the sigrok project the shipped weights, 94.8% right on simulated buses, named 60% of UART windows and 6% of SPI windows right. Found by comparing edge counts and pulse widths of simulated and recorded buses: random data only, and SPI data always one cycle after its clock where JTAG's moved in the same cycle, so the two were told apart by an artefact. On the corrected simulator the same weights are 75.4% right, and 85.5% of their confident answers are.
- The recipe (how much a recorded window counts, how many restarts) was chosen on 10 devices that set the margins, not on the held-out ones. The differences between the recipes tried were within the noise of 10 devices.
- The held-out devices were scored once. The result is mixed and stands as it is: I2C 75 to 94% right, UART 60 to 67%, SPI 6 to 27%; the one PS/2 keyboard 100 to 0% and the two Manchester devices 33 to 17%. Names a host would act on, three confident windows in a row: 25 of 228 recordings wrong before, 3 after.
- `ear/tests/test_real.py`: 23 bugs planted one at a time in the sigrok reader, in who is held out and in the scoring. The first version caught 20. It missed a score that counts windows instead of devices and sample rates in kHz taken for MHz; both are caught now. The third, a repeated level at the start of a file part, changes no result: `read` drops repeats. The tests themselves found one bug on the way, an empty header value in a session file read as the next line.
- `watch_triggers_on_the_ear` failed with the new weights: it relied on their being confident of one SPI stream. It now sets the margins to 0, so it tests Watch whatever the weights. The bug it was written for (the class source firing on any nonzero class) is still caught.
- Checks around the new weights (29 Dec): the first three confident windows in a row, the two recordings played to the RTL (`test/recorded.json`), which clocks train on recordings, and the tables in REPORT.md against the shipped weights. 15 bugs planted; 13 caught at first. A window that is confident and flagged unknown was not tested, and is now. The other moved one edge of a recording by 7 cycles, which changes no feature, since times are binned in octaves; moved by 2,430 cycles it is caught.

A listen-only I2C mode for the host software (29 Dec) was written, passed its self-test, and was dropped after its first run on the RTL. One SPI read takes longer than an I2C bit, so it put bytes in the wrong transaction; and `i2c_target.s` holds SCL low for some 20 cycles in every byte while it takes the host's answer, so it is never silent on the bus.

Host software (29 Dec): 24 bugs planted one at a time in `host/shruti_host.py` and `host/boards.py`: doubtful or unknown windows that count, a vote from a window that was missed or seen twice, speaking on a bus without firmware or before the programs are loaded, a full FIFO written to, the first read byte queued after the ACK, a byte sent after a NACK, MISO read after the clock edge and so on. The first version of `host/tests/selftest.py` caught 22. It missed a change of class that does not restart the count and missed windows that vote; with two more checks it catches all 24. The same file runs under CPython and MicroPython 1.22.

An outside opinion (29 Dec): `test/test_sigrok.py` saves the RTL's pins, one sample a core cycle, as sigrok sessions and has sigrok's decoders read them. They agree with this project's own models on UART, SPI in all four modes (and the flash ID above it), I2C at 100 and 400 kHz, WS2812, 1-Wire, PS/2 and Wiegand. With a bug planted in each of the seven programs all seven tests fail, six by what sigrok reads and 1-Wire, a reset at half length, because the thermometer model does not answer it. Two disagreements were looked into, and both are the decoder's:
- **PS/2:** it prints a frame at the first clock of the next one and then forgets that clock, so every second frame of a run is misread. The recorded waveform has 11 clocks a frame. The test gives it one frame at a time.
- **WS2812:** it calls a bit 1 if the line is high for more than half of it, which fits the original parts. `ws2812.s` for current parts holds a 1 high for exactly half, within the datasheet, and the decoder reads 0. The test uses the OLD build.
sigrok checks what the bits say, not the timing limits; those are the contracts' and the models' job. The tests are skipped where `sigrok-cli` is not installed. The test workflow installs it since 31 Dec; the netlist job does not have it.

### Firmware for the remaining buses (30 Dec)

JTAG, SWD, RC-5, a Manchester receiver, CAN and a low-speed USB device, with the hardware as it was. How each was checked is in `after-the-rtl.md`. What was found:

- **A wrong label in the Ear's test set.** `ear/real.yaml` read the remote control's recordings from `IR Toy IRDETECT`, which has the 36 kHz carrier in it; the code is on `IR Toy IRRX`. The Ear had been scored on 120 windows of a carrier called Manchester. It came out because the Manchester receiver read nothing sensible there. On the right signal the recordings are too short for one window, so the held-out devices are 44 instead of 45 and Manchester has one of them, with 5 windows, all wrong. The weights did not change: the remote had never been trained on.
- **And a trap in correcting it.** Held-out devices are drawn by a hash over the devices of a class. With one device fewer the draw moved an RFID card, which the weights are trained on, into the held-out half, where it scored 100%. The draw is now pinned to the one used in training (`DRAWN` in `ear/real.py`), and a test fails if a training device moves.
- **A receiver that never gave up.** `usb_ls_rx.s` took a line that was already idle when it started for a packet without an end. One recording begins like that; no model had.
- **An invariant that was not one.** The first loop invariant for `rc5_tx.s` left out that the line may still be at either level half a bit before the end. The prover refused it at once.
- **An estimate that was wrong.** The write-up said that CAN and low-speed USB do not fit 32 words, because of the CRC. Nobody had tried. The CRC is the host's now.
- **A gap in what we said, not in what we proved.** Three contracts, for the UART receiver, the SPI master and the write-only I2C master, cover two bytes from reset. The README and the write-up let a reader think that all of them cover any number; both say so now. (Closed on 31 Dec, below.)

Planted bugs, one at a time:

- **RTL bus tests (`test/test_buses.py`):** 13 bugs in the programs: a transmitter that does not give way, stuffed bits left in, no acknowledgement, TDO in the wrong order, SWDIO not let go, a USB receiver that hears its own packets, a line resting high and so on. 12 caught. The 13th samples a Manchester bit an eighth of a half bit after its middle instead of half of one, which makes no difference on clean edges; five tests on the simulator, with a clock a fifth off or late edges, fail on it.
- **On the routed netlist:** the six bus tests pass there too, at full length, with the netlist of commit e778b41. No timing is simulated there; that is the static timing report's job.
- **The netlist job stopped at an import (commit 72c035a).** `test_buses.py` pulled in the prover, and so Z3, which that job does not install; every machine it had run on had Z3. It cost an hour and a half of layout to find out. `fw/tests/test_rtl_test_imports.py` now loads each RTL test module without Z3 and numpy in a second, and fails with that import put back.
- **Contract of `rc5_tx.s`:** 6 bugs, all refused, each counterexample confirmed on the simulator.
- **Measured on the RTL, not chosen:** the 1.88 us of a CAN acknowledgement at 125 kbit/s and the 6.3 bit times of a USB answer are what the tests print, with the host's reading over SPI in them. The first version of the USB host took 8.1, because it waited for the most stuffed bits a byte can have instead of counting them.
- **A test that passed by luck.** The CAN node ran at 500 kbit/s first, passed alone and failed in the full suite. The model host cannot look at both engines within the 11 us between two frames. It runs at 250 kbit/s now and passes from six start offsets.

### Proofs for any number of bytes (31 Dec)

The UART receiver, the SPI master and the write-only I2C master were proved for two bytes from reset. They are now proved for any number, like the other 16 contracts, with the machine code unchanged. The I2C source got one label, for the proof to cut at.

- **What two bytes could not show.** A UART receiver or an SPI master that halts after its third byte passed the old proof; the new one refuses both. So does an I2C master without the pause between a STOP and the next START, since one transaction has no next START. That pause was measured before and is proved now.
- **Wider limits.** UART edges may be P/5 out of place instead of P/16, and the next start bit may come early by as much. The I2C slave may stretch every clock, up to 35 ms, instead of only the ninth, and may answer late; P goes to 65,535 instead of 2,000.
- **Planted bugs.** UART: 8, of which 4 are kept as tests. SPI: 5 for single bytes, 5 for bursts and 2 that begin after the second byte. I2C: 11. All refused. A ninth UART change, not clearing the ISR between frames, is accepted and makes no difference, because PUSH clears it.
- **A refusal is not always a bug.** An SPI master that falls a little further behind after each byte still sends every byte correctly, but does not return to the same state, so it is refused. The report then says "NOT PROVED for any number of bytes" and not "COUNTEREXAMPLE".
- **Checked from outside the prover.** 400 random UART bytes without a pause, the sender's clock 1.9% fast or slow, all arrive on the simulator. At P = 16 the start bit may be 3 cycles early and not 4, in the proof and on the simulator alike. `i2c_master.s` ran against a slave that stretches, answers and refuses at random: 150 runs, 383 transactions, judged from the two lines alone, none wrong. With a bug planted in the program that check fails too, for each of 5 bugs.
- **The first figure was wrong.** The contract said "2% off" for the sender's clock. The simulator took it, but 2% over ten bits is more than P/5, so the proof does not cover it. It says 1.9% now.
