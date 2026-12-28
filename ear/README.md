# ear: the on-die protocol identifier

| File | What it is |
| --- | --- |
| `SPEC.md` | The bit-exact definition the RTL must match: input path, windows, the 72 features, the ternary classifier, the weight chain |
| `inpath.py` | Synchroniser, glitch filter and edge detect, register by register as in `src/project.v` (checked against the RTL by `test/test.py`) |
| `features.py` | The feature extractor |
| `mlp.py` | The ternary classifier and the 1,344-bit weight chain |
| `protosim.py` | Protocol simulator: edge streams for UART, SPI, I2C, low-speed USB, CAN, JTAG/SWD, PS/2 and Manchester, each checked by decoding it back |
| `dataset.py`, `train.py` | Training data from the simulator, quantisation-aware training, export and evaluation of the exact integer model |
| `captures.py` | Recordings of real buses from a logic analyser (VCD, or CSV with a time column), in core clock cycles |
| `teach.py` | Retrains the Ear on such recordings, for `python -m shruti teach` |
| `weights/default.*` | The current weights (`.hex`, loaded over SPI) and configuration (`.json`) |
| `REPORT.md` | Accuracy, confusion matrix and out-of-distribution rates of the current weights |

```
python -m shruti train                     # regenerate weights/default.* and REPORT.md
python -m shruti train --mhz 50 --out w50 --report w50.md            # for a slower core clock
python -m shruti teach led*.vcd --as WS2812 --replace Manchester     # a bus it does not know
python -m shruti teach uart*.vcd --as UART                           # more of one it does
python -m pytest ear
```

`shruti teach` cuts the recordings into windows exactly as the chip would, trains with the simulated traffic of the other classes, and tests on recordings it did not train on: whole files if there are 5 or more, the end of each file if not. It writes the weights and the SPI writes that load them. The Ear has 8 classes, so a new bus takes the place of one. Learning a new bus can cost accuracy on the others, so the command prints every class next to the shipped weights' figure. Record a few devices at a few speeds: a recording of one device teaches that device.

`weights/ws2812.*` is a worked example, made by

```sh
python -m ear.demo leds
python -m shruti teach leds/*.vcd --as WS2812 --replace Manchester --out ear/weights/ws2812
```

`ear.demo` records the chip's own LED firmware on the instruction set simulator, at the 13 bit timings the datasheets allow at 60 MHz. Three of the 13 recordings were kept out of training: the taught weights name all 190 of their windows, 142 of them confidently; the shipped weights, which have no such class, call them CAN or Manchester. The other classes, simulated and held out: UART 82% (80% before), CAN 93% (96%), the rest 98% or more. On 3,650 windows of new frames every one was named right, 77% of them confidently; the rest were flagged as possibly unknown, so the class pins do not show those. At the original part's slowest timings (P = 28 to 30) that is about half. `test/test_protocols.py` runs the same weights on the RTL and the netlist.

**Weights belong to one core clock,** 60 MHz for those here. The interval histograms do not depend on speed, but two features per pin are the shortest and longest interval in cycles, on a log scale. Weights made for 50 MHz and used at 60 name CAN right 18% of the time instead of 90%. For another clock, give `train` or `teach` its `--mhz`.

Two limits to know when recording:
- Start the Ear, or the recording, after the bus is running. Intervals are measured against the shortest one in the window, so one pulse shorter than any of the bus's own, such as a line pulled low just before the first bit, can change the class of its window. The 3-of-5 filter removes pulses of up to 2 cycles.
- Sample at a few times the bus's fastest edge rate. A recording that misses pulses teaches a different bus.

Status: the numbers in `REPORT.md` come from simulated buses only; captures of real devices on the FPGA come next. The out-of-distribution flag, a floor on the best logit, flags almost none of the held-out protocols, and the confident flag does not catch them either (REPORT.md, last sections). A better unknown-traffic test is open work.
