# ear: the on-die protocol identifier

| File | What it is |
| --- | --- |
| `SPEC.md` | The bit-exact definition the RTL must match: input path, windows, the 72 features, the ternary classifier, the weight chain |
| `inpath.py` | Synchroniser, glitch filter and edge detect, register by register as in `src/project.v` (checked against the RTL by `test/test.py`) |
| `features.py` | The feature extractor |
| `mlp.py` | The ternary classifier and the 1,344-bit weight chain |
| `protosim.py` | Protocol simulator: edge streams for UART, SPI, I2C, low-speed USB, CAN, JTAG/SWD, PS/2 and Manchester, each checked by decoding it back |
| `dataset.py`, `train.py` | Training data from the simulator, quantisation-aware training, export and evaluation of the exact integer model |
| `captures.py` | Recordings of real buses from a logic analyser (sigrok's .sr, VCD, or CSV with a time column), in core clock cycles |
| `real.py`, `real.yaml`, `real.npz` | Real devices: 413 recordings of 84 devices from the sigrok project's examples, cut into windows (the 3 of one device are too short for any); which devices are trained on, which are held out, and the score |
| `teach.py` | Retrains the Ear on such recordings, for `python -m shruti teach` |
| `weights/default.*` | The current weights (`.hex`, loaded over SPI) and configuration (`.json`) |
| `REPORT.md` | Accuracy, confusion matrix and out-of-distribution rates of the current weights |

```
python -m shruti train                     # regenerate weights/default.* and REPORT.md
python -m shruti train --mhz 50 --out w50 --report w50.md            # for a slower core clock (simulated buses only)
python -m ear.real --devices               # the weights on every held-out device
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

`ear.demo` records the chip's own LED firmware on the instruction set simulator, at the 13 bit timings the datasheets allow at 60 MHz. Three of the 13 recordings were kept out of training: the taught weights name all 190 of their windows, 161 of them confidently; the shipped weights, which have no such class, call them Manchester. On 3,696 windows of new frames every one was named right, 97% of them confidently; the rest were flagged as possibly unknown, so the class pins do not show those. Learning it cost the other classes, simulated and held out: I2C 71% (85% before), SPI 73% (82%), PS/2 98% (100%); the rest did not lose. `test/test_protocols.py` runs the same weights on the RTL and the netlist.

**Weights belong to one core clock,** 60 MHz for those here. The interval histograms do not depend on speed, but two features per pin are the shortest and longest interval in cycles, on a log scale. Weights made for 50 MHz and used at 60 name CAN right 18% of the time instead of 90%. For another clock, give `train` or `teach` its `--mhz`.

Two limits to know when recording:
- Start the Ear, or the recording, after the bus is running. Intervals are measured against the shortest one in the window, so one pulse shorter than any of the bus's own, such as a line pulled low just before the first bit, can change the class of its window. The 3-of-5 filter removes pulses of up to 2 cycles.
- Sample at a few times the bus's fastest edge rate. A recording that misses pulses teaches a different bus.

**Real devices.** The weights are trained on simulated buses and on recordings of real devices, which count half as much per class. Half of the devices of each class are held out, drawn by a hash of their names, and `REPORT.md` scores them apart. The windows in `real.npz` were cut for 60 MHz, so weights for another clock, and for another input filter, come from simulated buses only. To cut them again: `python -m ear.real --collect <a checkout of sigrok-dumps>`, which also writes `test/recorded.json`, the edges of two held-out recordings that `test/test_host.py` plays to the RTL.

Status: no window has come from the chip itself or from the FPGA yet. The weights are cautious: on simulated CAN no window is confident, on simulated UART 0 to 2% are (REPORT.md, "Coverage by speed"). The out-of-distribution flag, a floor on the best logit, flags almost none of the held-out protocols, and the confident flag does not catch them either (REPORT.md, last sections). A better unknown-traffic test is open work.
