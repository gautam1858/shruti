# test: the RTL against the models

[cocotb](https://docs.cocotb.org/en/stable/) tests on Icarus Verilog 12 or later (the netlist needs 13). They load programs over the chip's SPI port, as a host does, and put the device models of `fw/peers*.py` on its pins.

| File | What it tests |
| --- | --- |
| `test.py` | The engines against the instruction set simulator, every register in every cycle, on random programs; the input path, the Ear and Watch against their reference models; host registers; UART, SPI, I2C |
| `test_protocols.py` | Protocols written after the hardware: WS2812, DShot, 1-Wire, PS/2, Wiegand, reads from the I2C target; Watch on an injected fault; the Ear taught a new bus |
| `test_buses.py` | CAN, low-speed USB, JTAG, SWD, RC-5, with the host's half of the work done over SPI in real time |
| `test_host.py` | The host software of `host/`: listen, name the bus, load the proved program, answer |
| `test_sigrok.py` | sigrok's decoders read the pins. Skipped without `sigrok-cli` (`apt install sigrok-cli`) |
| `harness.py` | The SPI host, stimulus and live device models that the tests share |
| `pictures.py` | Draws the waveforms in the write-up from the recorded pins |

```sh
make                                                   # everything; 15 to 25 minutes
make COCOTB_TEST_MODULES=test_buses                    # one file
make COCOTB_TEST_MODULES=test_buses COCOTB_TEST_FILTER=rc5       # one test
make FST=                                              # no waveform file; faster
make GATES=yes                                         # the routed netlist, copied to gate_level_netlist.v
```

`tb.fst` has the waveforms, for `gtkwave tb.fst tb.gtkw` or `surfer tb.fst`. The gate-level run is done by the `gds` workflow on every push; it uses fewer or shorter cases and skips the longest tests.
