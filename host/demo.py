"""The demo, for a board: listen to a bus, and answer it only if the Ear is sure of what it is.

Copy the folder that `python -m host.pack <folder>` makes to the board, then

    import demo; demo.run(boards.pico(60000000))            # a Pico and an FPGA
    import demo; demo.run(boards.demo_board())              # the Tiny Tapeout demo board

It names the bus on B2 and B3. If that is I2C it becomes a device with 8 registers at address
0x50 on that bus; on any other bus, and while it is unsure, it stays silent."""

import json

from shruti_host import I2cRegisters, Shruti, answer


def run(xfer, registers=None, forever=True):
    chip = Shruti(xfer)
    chip.check()
    with open("ear.json") as f:
        weights = json.load(f)
    with open("firmware.json") as f:
        firmware = json.load(f)
    print("listening on B2 and B3 ...")
    name = answer(chip, weights, firmware)
    if name is None:
        print("not sure of any bus I have proved firmware for: staying silent")
        return None
    print("this is", name, "- answering at address 0x50")
    device = I2cRegisters(chip, 0x50, registers or [0x53, 0x68, 0x72, 0x75, 0x74, 0x69, 0, 0])
    while forever:
        reads = device.reads
        device.poll()
        if device.reads != reads:
            print("read from register", device.at - 1, "| registers", device.registers)
    return device
