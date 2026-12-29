"""The host side of Shruti, in plain Python: the same file runs under MicroPython on a Pico or the
Tiny Tapeout demo board, and under CPython against the RTL (test/test_host.py). No dependencies.

    chip = Shruti(xfer)

`xfer(data)` is one SPI transaction: chip select low, the bytes of `data`, chip select high. It
returns as many bytes, the ones read meanwhile. host/boards.py has one for each board. The
registers and the rules are in docs/host-interface.md.

Programs and weights come as the lists of transactions that `python -m shruti load --out` and
`shruti teach` write as JSON. The proof runs on the computer that makes them, not here: a file
from `load` holds only words that were proved."""

READ, WRITE = 0x80, 0x00
SYNC, FILTER, RELEASE, LEVELS, ID, VERSION, RUN_ALL = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6
EAR_CTRL, EAR_SEL, EAR_RESULT, EAR_WINDOWS = 0xB0, 0xB1, 0xBA, 0xBD
WATCH_CTRL, WATCH_COUNT, WATCH_DATA = 0xE0, 0xE4, 0xEA
EM = (0x80, 0x90)
CTRL, FLAGS, TXFIFO, RXFIFO, RXCOUNT = 0, 1, 6, 7, 8
FIFO = 4                                                    # bytes in each FIFO
CLASSES = ("UART", "SPI", "I2C", "USB-LS", "CAN", "JTAG/SWD", "PS/2", "Manchester")


class ShrutiError(Exception):
    pass


class Shruti:
    patience = 100000                                       # looks at a register that does not change

    def __init__(self, xfer):
        self.xfer = xfer

    # -- registers ----------------------------------------------------------------------------

    def write(self, address, *data):
        self.xfer([WRITE, address] + list(data))

    def read(self, address, n=1):
        return list(self.xfer([READ, address] + [0] * n))[2:]

    def check(self):
        """Is it there? Raises if the wiring, the clock or the reset is wrong."""
        got = self.read(ID, 2)
        if got != [0x53, 0x11]:
            raise ShrutiError("no Shruti here: ID and VERSION read %s, not [83, 17]" % got)

    # -- the Event Machines -------------------------------------------------------------------

    def send(self, writes):
        """The transactions of a JSON file from `shruti load` or `shruti teach`."""
        for w in writes:
            self.xfer(w)

    def start(self, engines=0b01):
        """Bit 0 is engine 0. Engines started together start in the same cycle."""
        self.write(RUN_ALL, engines)

    def stop(self, release=0xFF):
        """Stop both engines and let go of the pins in the mask."""
        self.write(RUN_ALL, 0)
        self.write(RELEASE, release)

    def flags(self, em=0):
        """What went wrong since the engine started: a set of LATE, OVF and UNF."""
        got = self.read(EM[em] + FLAGS)[0]
        return set(name for bit, name in ((1, "LATE"), (2, "OVF"), (3, "UNF")) if got >> bit & 1)

    def waiting(self, em=0):
        return self.read(EM[em] + RXCOUNT)[0]

    def put(self, data, em=0):
        """Queue bytes for the engine, never more than there is room for. Waits for room."""
        data, looks = list(data), 0
        while data:
            room = FIFO - self.read(EM[em] + TXFIFO)[0]
            if room > 0:
                self.write(EM[em] + TXFIFO, *data[:room])
                data, looks = data[room:], 0
            looks += 1
            if looks > self.patience:
                raise ShrutiError("engine %d takes no bytes: is it running?" % em)

    def get(self, em=0):
        """The bytes the engine has pushed, maybe none."""
        n = self.waiting(em)
        return self.read(EM[em] + RXFIFO, n) if n else []

    # -- the Ear ------------------------------------------------------------------------------

    def listen(self, weights, classes=CLASSES, agree=3, windows=100):
        """Load the Ear's weights, and name the bus on the pins it watches: the class that
        `agree` windows in a row were confident of, or None if that does not happen within
        `windows` windows. One doubtful window starts the count again."""
        self.write(EAR_CTRL, 0)
        self.send(weights)
        self.write(EAR_CTRL, 1)
        last, seen, same, name, looks = self.read(EAR_WINDOWS)[0], 0, 0, None, 0
        while seen < windows:
            now = self.read(EAR_WINDOWS)[0]
            if now == last:                                 # windows end on a quiet bus too
                looks += 1
                if looks > self.patience:
                    raise ShrutiError("the Ear is not running: is the clock on?")
                continue
            r, new = self.read(EAR_RESULT)[0], (now - last) & 0xFF
            seen, last, looks = seen + new, now, 0
            sure = r & 0x08 and not r & 0x10                # CONFIDENT, and not OOD
            if not sure:
                same, name = 0, None
                continue
            if classes[r & 7] != name:
                same, name = 0, classes[r & 7]
            same += 1                                       # a window it was too slow to see is none
            if same >= agree:
                return name
        return None

    # -- Watch --------------------------------------------------------------------------------

    def recording(self):
        """Watch's recorder, oldest entry first: (cycle, levels) with the levels of B0-B7 in bits
        0-7 and M0-M3 in bits 8-11. The recorder keeps 16 bits of the time; the cycles here
        count from the first entry and assume that no two are 65,536 or more apart."""
        n = self.read(WATCH_COUNT)[0]
        self.write(WATCH_DATA, 0)                           # from the oldest
        raw, out, now, last = self.read(WATCH_DATA, 4 * n) if n else [], [], 0, None
        for i in range(0, 4 * n, 4):
            t = raw[i] | raw[i + 1] << 8
            now += 0 if last is None else (t - last) & 0xFFFF
            last = t
            out.append((now, raw[i + 2] | raw[i + 3] << 8))
        return out


class I2cRegisters:
    """An I2C device with registers, on fw/i2c_target.s (engine 0) and fw/i2c_target_read.s
    (engine 1). Call `poll` often: the engines hold the clock low while they wait for it, so a
    slow host makes the bus slow, not wrong. The first byte written is the register number, the
    rest go to that register and the ones after it; a read starts at the last one named."""

    def __init__(self, chip, address, registers):
        self.chip, self.address, self.registers = chip, address, registers
        self.at, self.state, self.reads = 0, "idle", 0

    def _next(self):
        self.chip.write(EM[1] + TXFIFO, self.registers[self.at % len(self.registers)])
        self.at += 1

    def poll(self):
        """One step, if the bus is waiting for one."""
        chip = self.chip
        if self.state == "read" and chip.waiting(1):
            if not chip.read(EM[1] + RXFIFO)[0] & 1:
                self._next()                                # ACK: the master wants another
        if not chip.waiting(0):
            return
        x = chip.read(EM[0] + RXFIFO)[0]
        if chip.read(SYNC)[0] & 0b100:                      # START: this byte is an address
            chip.write(SYNC, 0)
            if x >> 1 != self.address:
                self.state = "other"
            elif x & 1:
                self.state, self.reads = "read", self.reads + 1
                self._next()                                # before the ACK
            else:
                self.state = "number"
            chip.write(EM[0] + TXFIFO, 0xFF if self.state == "other" else 0x00)
        elif self.state in ("read", "other"):
            chip.write(EM[0] + TXFIFO, 0xFF)                # leave the ACK to someone else
        else:
            if self.state == "number":
                self.at, self.state = x, "write"
            else:
                self.registers[self.at % len(self.registers)] = x
                self.at += 1
            chip.write(EM[0] + TXFIFO, 0x00)


def answer(chip, weights, firmware, agree=3, windows=100):
    """Listen first, speak after: name the bus, and only if the Ear is sure of a class that
    `firmware` has proved programs for, load and start them. `firmware` maps a class to
    (engine mask, [transactions of each program]). Returns the class, or None if the chip stays
    silent; until then no engine has run and no pin has been driven."""
    name = chip.listen(weights, agree=agree, windows=windows)
    if name not in firmware:
        return None
    engines, programs = firmware[name]
    for writes in programs:
        chip.send(writes)
    chip.write(SYNC, 0)
    chip.start(engines)
    return name
