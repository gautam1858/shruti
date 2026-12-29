# host: the software on the other side of the SPI port

Plain Python for the microcontroller next to the chip. The same files run under MicroPython on a board and under CPython against the RTL.

| File | Contents |
| --- | --- |
| `shruti_host.py` | The driver: registers, engines and FIFOs, the Ear, Watch's recorder, an I2C register device on the two target programs, and `answer`, which listens first and speaks only if the Ear is sure of a bus that has proved firmware |
| `boards.py` | How each board makes an SPI transaction: a Pico wired to the FPGA, and the Tiny Tapeout demo board through its own SDK |
| `demo.py` | The demo: name the bus on B2 and B3 and, if it is I2C, become a device on it |
| `pack.py` | `python -m host.pack <folder>` proves the firmware and writes a folder to copy to the board |

```
python -m host.pack board                 # on the computer: proofs, weights, files
mpremote cp board/* :                     # to the board
>>> import boards, demo                   # on the board
>>> demo.run(boards.pico(60000000))       # or boards.demo_board()
```

The proof runs on the computer. The board gets only words that were proved, and it checks nothing itself.

## Rules the driver keeps

- A bus is named when 3 windows in a row are confident of the same class and not flagged unknown. A doubtful window starts the count again, and a window the host was too slow to see does not vote.
- Until then no engine is started, so no bus pin is driven.
- It never writes to a full FIFO, and it gives up with an error, not silence, if an engine takes no bytes or the Ear's windows stop.
- SPI mode 0, SCK at most an eighth of the core clock (7.5 MHz at 60 MHz), MISO read before or at the rising edge of SCK. `machine.SoftSPI` reads later and is not used.

## What is tested, and what is not

- `host/tests`: the driver against a model of the port, under CPython and MicroPython 1.22; 24 bugs planted one at a time, all caught (`docs/verification-log.md`).
- `test/test_host.py`: the driver on the RTL. It moves bytes over a UART link. It answers an I2C master that polls a device which is not there: silent until the Ear is sure, then the proved target is loaded and every later poll is answered. On an SPI bus and on noise no pin is ever driven. With a recording of a real I2C device played to the pins it recognises I2C and starts the target; with one of a real USB device it recognises low-speed USB, has no firmware for it, and stays silent.
- No board has run any of this. The pin numbers in `boards.py` come from the boards' documentation, and the demo board's SDK is not imported in any test.
