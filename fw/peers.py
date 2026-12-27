"""Python models of the devices the firmware talks to.

Reactive peers (SPI slave, I2C slave and master, open-drain wiring) are iss.Device subclasses:
they watch the pads every evaluated cycle and answer by scheduling external level changes, one
cycle after the edge that caused them at the earliest. The UART peers are a stimulus generator
(transmitter) and a trace decoder (receiver).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from iss import Device

# -- UART ---------------------------------------------------------------------------------


def uart_stimulus(pin: int, data: Sequence[int], period: float, start: int = 10,
                  gap: float = 0.0, stop_bits: Optional[Sequence[int]] = None
                  ) -> List[Tuple[int, int, int]]:
    """Edges of 8N1 frames on `pin` at a (possibly fractional) bit period. `gap` is idle time
    between frames in bit periods. `stop_bits` optionally overrides each frame's stop level."""
    edges: List[Tuple[int, int, int]] = []
    t, level = float(start), 1
    for k, byte in enumerate(data):
        stop = 1 if stop_bits is None else stop_bits[k]
        bits = [0] + [(byte >> i) & 1 for i in range(8)] + [stop]
        for i, v in enumerate(bits):
            if v != level:
                edges.append((round(t + i * period), pin, v))
                level = v
        t += (10 + gap) * period
        if level == 0:                        # line must idle high between frames
            edges.append((round(t - gap * period), pin, 1))
            level = 1
    return edges


def uart_decode(trace: Sequence[Tuple[int, int]], initial: int, period: float,
                end: int) -> List[Tuple[int, int, bool]]:
    """Receive 8N1 frames from a pin's (cycle, level) change list, sampling mid-bit. The
    period may be fractional (a receiver at the exact nominal baud rate). Returns (start
    cycle, byte, stop bit ok)."""
    def level_at(c: int) -> int:
        lvl = initial
        for t, v in trace:
            if t > c:
                break
            lvl = v
        return lvl

    frames = []
    i, n = 0, len(trace)
    while i < n:
        t, v = trace[i]
        if v == 0 and level_at(t - 1) == 1 and t + 10 * period <= end + period:
            byte = sum(level_at(t + period // 2 + (k + 1) * period) << k for k in range(8))
            stop = level_at(t + period // 2 + 9 * period) == 1
            frames.append((t, byte, stop))
            limit = t + 9 * period + period // 2
            while i < n and trace[i][0] <= limit:
                i += 1
            continue
        i += 1
    return frames


# WS2812B limits in us, (min, max): high and low time of a 0 and of a 1, and the reset time
WS2812_CURRENT = {"high": ((0.22, 0.38), (0.58, 1.0)), "low": ((0.58, 1.0), (0.58, 1.0)),
                  "reset": 280.0}                        # datasheet V3
WS2812_ORIGINAL = {"high": ((0.25, 0.55), (0.70, 1.0)), "low": ((0.70, 1.0), (0.25, 0.55)),
                   "reset": 50.0}                        # 0.4 and 0.85 us, +-0.15 us


def ws2812_decode(trace: Sequence[Tuple[int, int]], hz: float, part=WS2812_CURRENT):
    """WS2812B LED input: decode (cycle, level) edges into frames of bytes, one frame per
    reset, holding every pulse to the part's datasheet limits. Returns (frames, errors); a low
    time that is too long but shorter than the reset is an error, as LEDs may take it for one."""
    us = lambda c: c * 1e6 / hz
    frames, bits, errors = [[]], [], []
    edges = [(c, v) for i, (c, v) in enumerate(trace) if i == 0 or v != trace[i - 1][1]]
    for i, (c, v) in enumerate(edges):
        if v != 1:
            continue
        if i + 1 == len(edges):
            errors.append(f"{c}: the line stays high")
            break
        high = us(edges[i + 1][0] - c)
        bit = next((b for b, (lo, hi) in enumerate(part["high"]) if lo <= high <= hi), None)
        if bit is None:
            errors.append(f"{c}: high for {high:.3f} us")
            continue
        bits.append(bit)
        low = us(edges[i + 2][0] - edges[i + 1][0]) if i + 2 < len(edges) else None
        if len(bits) == 8:
            frames[-1].append(int("".join(map(str, bits)), 2))
            bits = []
        if low is None or low >= part["reset"]:
            if bits:
                errors.append(f"{c}: reset after {len(bits)} bits of a byte")
                bits = []
            if low is not None:
                frames.append([])
        elif not part["low"][bit][0] <= low <= part["low"][bit][1]:
            errors.append(f"{c}: low for {low:.3f} us after a {bit}")
    return frames, errors


def dshot_decode(trace: Sequence[Tuple[int, int]], hz: float, rate: float = 600e3,
                 tolerance: float = 0.05):
    """DShot ESC input: decode (cycle, level) edges into 16-bit frames. The published figures are
    nominal (a bit of 1/rate, high for 3/8 or 3/4 of it), so this holds every bit and pulse to
    within `tolerance` of a bit time of them. Returns (frames, errors), a frame being (throttle,
    telemetry request); a wrong checksum or bit count is an error, as an ESC drops the frame."""
    bit = hz / rate
    edges = [(c, v) for i, (c, v) in enumerate(trace) if i == 0 or v != trace[i - 1][1]]
    rises = [i for i, (_, v) in enumerate(edges) if v == 1]
    frames, bits, errors = [], [], []
    for n, i in enumerate(rises):
        c = edges[i][0]
        if i + 1 == len(edges):
            errors.append(f"{c}: the line stays high")
            break
        high = (edges[i + 1][0] - c) / bit
        value = next((b for b, x in enumerate((0.375, 0.75)) if abs(high - x) <= tolerance), None)
        if value is None:
            errors.append(f"{c}: high for {high:.2f} of a bit")
            value = 0
        bits.append(value)
        period = (edges[rises[n + 1]][0] - c) / bit if n + 1 < len(rises) else None
        if period is not None and abs(period - 1) <= tolerance:
            continue
        if period is not None and period < 2:             # an ESC needs a pause to resync
            errors.append(f"{c}: a bit of {period:.2f} bit times")
        word = int("".join(map(str, bits)), 2)
        data = word >> 4
        if len(bits) != 16:
            errors.append(f"{c}: {len(bits)} bits in a frame")
        elif (data ^ data >> 4 ^ data >> 8) & 0xF != word & 0xF:
            errors.append(f"{c}: wrong checksum in {word:04X}")
        else:
            frames.append((data >> 1, data & 1))
        bits = []
    return frames, errors


def wiegand_decode(trace: Sequence[Tuple[int, int, int]], d0: int, d1: int, hz: float):
    """Door controller with a 26-bit Wiegand input: pulses of 20-100 us, 0.2-20 ms from one to
    the next (limits quoted from SIA AC-01), a card ending at a longer pause. Returns (cards,
    errors), a card being (facility code, card number) with both parity bits checked."""
    us = lambda c: c * 1e6 / hz
    pulses, low, errors = [], {d0: None, d1: None}, []
    for c, p, v in trace:
        if p not in low:
            continue
        if v == 0:
            if any(x is not None for x in low.values()):
                errors.append(f"{c}: both lines low")
            low[p] = c
        elif low[p] is not None:
            pulses.append((low[p], int(p == d1)))
            if not 20 <= us(c - low[p]) <= 100:
                errors.append(f"{low[p]}: a pulse of {us(c - low[p]):.1f} us")
            low[p] = None
    cards, bits = [], []
    for i, (c, b) in enumerate(pulses):
        bits.append(b)
        gap = us(pulses[i + 1][0] - c) if i + 1 < len(pulses) else None
        if gap is not None and gap < 200:
            errors.append(f"{c}: {gap:.1f} us to the next pulse")
        if gap is None or gap > 20_000:
            if len(bits) != 26:
                errors.append(f"{c}: {len(bits)} bits in a card")
            elif sum(bits[:13]) % 2 != 0 or sum(bits[13:]) % 2 != 1:
                errors.append(f"{c}: wrong parity")
            else:
                word = int("".join(map(str, bits[1:25])), 2)
                cards.append((word >> 16, word & 0xFFFF))
            bits = []
    return cards, errors


# -- PS/2 ---------------------------------------------------------------------------------


class Ps2Host(Device):
    """The PC side of a PS/2 port receiving from a keyboard or mouse. It takes a bit at each
    clock fall and holds the device to the usual limits: clock low and high for 30-50 us, data
    changing at least 5 us after the clock rises and 5-25 us before it falls. `inhibit` lists
    (cycle, cycles) in which it holds the clock low; a frame cut off by that is dropped.
    `after_byte` also holds the clock for that many cycles right after each frame's last fall,
    as controllers do while they handle the byte."""

    def __init__(self, clk: int, data: int, hz: float, inhibit: Sequence[Tuple[int, int]] = (),
                 after_byte: int = 0):
        self.clk, self.data, self.hz = clk, data, hz
        self.inhibit, self.after_byte = list(inhibit), after_byte
        self.received: List[int] = []
        self.errors: List[str] = []

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = (sim.pad[self.clk], sim.pad[self.data])
        self.bits: List[int] = []
        self.fell = self.rose = self.moved = None
        self.held_until = -1
        self.planned = False

    def _limit(self, c: int, what: str, since: Optional[int], lo: float, hi: float) -> None:
        us = None if since is None else (c - since) * 1e6 / self.hz
        if us is not None and not lo <= us <= hi:
            self.errors.append(f"{c}: {what} {us:.1f} us")

    def on_cycle(self, c: int) -> None:
        if not self.planned:
            self.planned = True
            for at, n in self.inhibit:
                self.sim.set_external(self.clk, 0, at)
                self.sim.set_external(self.clk, 1, at + n)
        clk, data = self.sim.pad[self.clk], self.sim.pad[self.data]
        was_clk, was_data = self.prev
        self.prev = (clk, data)
        for at, n in self.inhibit:
            if at <= c < at + n:
                self.held_until = at + n
        if c <= self.held_until:                          # our own edges, or masked ones
            if len(self.bits) < 11:
                self.bits = []
            self.fell = self.rose = self.moved = None
            if clk == 0:
                return
        if data != was_data:
            if self.bits:
                self._limit(c, "data changes after the clock rises by", self.rose, 5, 1e9)
            self.moved = c
        if clk == was_clk:
            return
        if clk == 1:
            self._limit(c, "clock low for", self.fell, 30, 50)
            self.rose = c
            return
        if self.bits:
            self._limit(c, "clock high for", self.rose, 30, 50)
        self._limit(c, "data set up for", self.moved, 5, 25 if self.bits else 1e9)
        self.moved, self.fell = None, c
        self.bits.append(data)
        if len(self.bits) == 11:
            byte = sum(b << i for i, b in enumerate(self.bits[1:9]))
            if self.bits[0] != 0 or self.bits[10] != 1 or sum(self.bits[1:10]) % 2 != 1:
                self.errors.append(f"{c}: bad frame {self.bits}")
            else:
                self.received.append(byte)
            self.bits, self.rose = [], None
            if self.after_byte:
                self.sim.set_external(self.clk, 0, c + 1)
                self.sim.set_external(self.clk, 1, c + 1 + self.after_byte)
                self.held_until = c + 1 + self.after_byte

    def next_event(self, c: int) -> Optional[int]:
        later = [t for at, n in self.inhibit for t in (at, at + n) if t > c]
        return min(later) if later else None


# -- 1-Wire -------------------------------------------------------------------------------


class Ds18b20(Device):
    """A DS18B20 thermometer on a 1-Wire bus: presence pulse, Skip, Read, Match and Search ROM,
    Convert T and Read Scratchpad. It holds the master to the datasheet's limits and, being allowed to
    sample a write slot anywhere from 15 to 60 us after its start, demands a steady level
    there. `slow` picks the end of each of its own ranges: presence after 60 us or 15 us, and
    a 0 held 15 us, the least the datasheet promises, or 45 us."""

    SKIP, READ_ROM, MATCH, SEARCH = 0xCC, 0x33, 0x55, 0xF0
    CONVERT, READ = 0x44, 0xBE

    def __init__(self, dq: int, hz: float, temperature: float = 25.0, slow: bool = False,
                 rom: Sequence[int] = (0x28, 1, 2, 3, 4, 5, 6)):
        from fw.host import onewire_crc
        self.dq, self.hz, self.slow = dq, hz, slow
        raw = round(temperature * 16) & 0xFFFF
        pad = [0x50, 0x05, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10]        # 85 C until converted
        self.pad_after = [raw & 0xFF, raw >> 8] + pad[2:]
        self.scratch, self.rom = pad, list(rom) + [onewire_crc(rom)]
        self.commands: List[int] = []
        self.resets = 0
        self.errors: List[str] = []

    def attach(self, sim) -> None:
        super().attach(sim)
        self.level = sim.pad[self.dq]
        self.fell = self.rose = None
        self.mine_until = -1                              # we hold the line low until then
        self.bits: List[int] = []
        self.sending: List[int] = []
        self.state = "idle"

    def _us(self, us: float) -> int:
        return round(us * self.hz / 1e6)

    def _pull(self, c: int, start_us: float, us: float) -> None:
        self.sim.set_external(self.dq, 0, c + max(1, self._us(start_us)))
        self.sim.set_external(self.dq, 1, c + max(1, self._us(start_us)) + self._us(us))
        self.mine_until = c + self._us(start_us) + self._us(us) + 1

    def on_cycle(self, c: int) -> None:
        level = self.sim.pad[self.dq]
        if level == self.level:
            return
        self.level = level
        if level == 0:
            if c <= self.mine_until and self.state == "present":
                return                                    # our own presence pulse
            if self.rose is not None and self.state != "idle":
                high = (c - self.rose) * 1e6 / self.hz
                if self.state == "present" and (c - self.reset_end) * 1e6 / self.hz < 480:
                    self.errors.append(f"{c}: a slot within 480 us of the reset")
                elif high < 1:
                    self.errors.append(f"{c}: recovery of {high:.2f} us")
                if self.fell is not None and (c - self.fell) * 1e6 / self.hz < 61:
                    self.errors.append(f"{c}: a slot of {(c - self.fell) * 1e6 / self.hz:.1f} us")
            if self.state == "present":
                self.state = "rom"
            self.fell = c
            if self.sending and self.state in ("send", "search"):
                if self.sending.pop(0) == 0:
                    self._pull(c, 0, 45 if self.slow else 15)
                self.sent_bit = True
            else:
                self.sent_bit = False
            return
        if self.state == "present" and c <= self.mine_until + 1 and self.fell is None:
            self.rose = c
            return                                        # the end of our presence pulse
        low = (c - self.fell) * 1e6 / self.hz if self.fell is not None else 0
        self.rose = c
        if low >= 480:
            self.resets += 1
            self.reset_end, self.fell = c, None
            self.bits, self.sending, self.state = [], [], "present"
            self._pull(c, 60 if self.slow else 15, 240 if self.slow else 60)
        elif self.state in ("rom", "function", "match", "search") and not self.sent_bit:
            if low <= 15:
                if low < 1:
                    self.errors.append(f"{c}: low for {low:.2f} us")
                self._bit(1)
            elif 60 <= low <= 120:
                self._bit(0)
            else:
                self.errors.append(f"{c}: low for {low:.1f} us, neither a 0 nor a 1")

    def _bit(self, b: int) -> None:
        from fw.host import onewire_crc
        self.bits.append(b)
        if self.state in ("match", "search"):                 # drop out at the first other bit
            code = [x >> i & 1 for x in self.rom for i in range(8)]
            n = len(self.bits)
            if self.bits[-1] != code[n - 1]:
                self.state = "idle"
            elif n == 64:
                self.state, self.bits = "function", []
            elif self.state == "search":
                self.sending = [code[n], 1 - code[n]]
            return
        if len(self.bits) < 8:
            return
        byte = sum(x << i for i, x in enumerate(self.bits))
        self.bits = []
        self.commands.append(byte)
        send = None
        if self.state == "rom":
            self.state = "function"
            if byte == self.READ_ROM:
                send = self.rom
            elif byte == self.MATCH:
                self.state = "match"
            elif byte == self.SEARCH:
                self.state, self.sending = "search", [self.rom[0] & 1, 1 - (self.rom[0] & 1)]
            elif byte != self.SKIP:
                self.state = "idle"
        else:
            self.state = "idle"
            if byte == self.CONVERT:
                self.scratch = self.pad_after
            elif byte == self.READ:
                send = self.scratch + [onewire_crc(self.scratch)]
        if send:
            self.sending = [x >> i & 1 for x in send for i in range(8)]
            self.state = "send"


class OneWireBus(Device):
    """Several 1-Wire devices on one line, which is low while any of them pulls. They answer in
    the same slot, so their pulls of one cycle are joined into one before they are applied."""

    def __init__(self, devices: Sequence[Ds18b20]):
        self.devices, self.pulls = list(devices), []

    def attach(self, sim) -> None:
        super().attach(sim)
        for d in self.devices:
            d.attach(sim)
            d._pull = lambda c, a, us, d=d: self._pull(d, c, a, us)

    def _pull(self, d: Ds18b20, c: int, start_us: float, us: float) -> None:
        a = c + max(1, d._us(start_us))
        self.pulls.append((a, a + d._us(us)))
        d.mine_until = c + d._us(start_us) + d._us(us) + 1

    def on_cycle(self, c: int) -> None:
        for d in self.devices:
            d.on_cycle(c)
        low = None
        for a, b in sorted(self.pulls):
            if low is None or a > low:                        # a new pull, not an overlap
                self.sim.set_external(self.devices[0].dq, 0, a)
            low = b if low is None else max(low, b)
            if all(x > low for x, _ in self.pulls if x > a):
                self.sim.set_external(self.devices[0].dq, 1, low)
        self.pulls = []


# -- SPI ----------------------------------------------------------------------------------


@dataclass
class SpiSlave(Device):
    """SPI slave in any mode (CPOL = mode >> 1, CPHA = mode & 1), MSB first. SCK idles at
    CPOL; the leading edge leaves the idle level. With CPHA = 0 it drives bit 7 when CS falls,
    samples MOSI on leading edges and shifts MISO after trailing edges; with CPHA = 1 it
    shifts MISO after leading edges and samples on trailing edges. MISO changes one cycle
    after the edge the slave sees. A select may carry any number of bytes: `received` has
    them all in order and `transfers` one list per select."""

    sck: int
    mosi: int
    miso: int
    cs: int
    responses: List[int] = field(default_factory=list)
    received: List[int] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    sample_times: List[int] = field(default_factory=list)   # cycles of the sampling edges
    mode: int = 0
    transfers: List[List[int]] = field(default_factory=list)

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = {p: sim.pad[p] for p in (self.sck, self.mosi, self.cs)}
        self.mosi_changed = -1
        self.selected = False

    def on_cycle(self, c: int) -> None:
        pad = self.sim.pad
        cpol, cpha = self.mode >> 1, self.mode & 1
        sck, mosi, cs = pad[self.sck], pad[self.mosi], pad[self.cs]
        if mosi != self.prev[self.mosi]:
            self.mosi_changed = c
        leading = self.prev[self.sck] == cpol and sck != cpol
        trailing = self.prev[self.sck] != cpol and sck == cpol
        sample, shift = (leading, trailing) if cpha == 0 else (trailing, leading)
        if self.prev[self.cs] == 1 and cs == 0:
            self.selected, self.bit, self.inb, self.cur = True, 0, 0, []
            if cpha == 0:                     # bit 7 goes out with CS
                self.sim.set_external(self.miso, (self._reply() >> 7) & 1, c + 1)
            if sck != cpol:
                self.errors.append(f"{c}: CS fell with SCK not at its idle level")
        elif self.selected and sample:
            if self.mosi_changed == c:
                self.errors.append(f"{c}: MOSI changed on the sampling edge")
            self.inb = ((self.inb << 1) | mosi) & 0xFF
            self.bit += 1
            self.sample_times.append(c)
            if self.bit % 8 == 0:
                if self.responses:
                    self.responses.pop(0)
                self.received.append(self.inb)
                self.cur.append(self.inb)
        elif self.selected and shift:         # present the next bit
            self.sim.set_external(self.miso, (self._reply() >> (7 - self.bit % 8)) & 1, c + 1)
        if self.prev[self.cs] == 0 and cs == 1 and self.selected:
            self.selected = False
            if self.bit == 0 or self.bit % 8:
                self.errors.append(f"{c}: CS rose after {self.bit} clocks")
            self.transfers.append(self.cur)
        self.prev = {self.sck: sck, self.mosi: mosi, self.cs: cs}

    def _reply(self) -> int:
        """The byte being shifted out; it is used up when its last bit is sampled."""
        return self.responses[0] if self.responses else 0xFF


# -- I2C ----------------------------------------------------------------------------------


@dataclass
class I2cSlave(Device):
    """I2C slave on open-drain SCL/SDA. ACKs its address and data bytes unless told to NACK,
    and can stretch the clock after each ACK. Records every transaction and protocol events."""

    scl: int
    sda: int
    address: int = 0x50
    nack_at: Optional[int] = None         # byte index (0 = address) to NACK
    stretch: int = 0                      # cycles to hold SCL low after each ACK clock
    transactions: List[List[int]] = field(default_factory=list)
    events: List[Tuple[int, str]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev_scl, self.prev_sda = sim.pad[self.scl], sim.pad[self.sda]
        self.active = False
        self.cur: List[int] = []
        self.bit, self.shift, self.acking, self.addressed = 0, 0, False, False

    def on_cycle(self, c: int) -> None:
        scl, sda = self.sim.pad[self.scl], self.sim.pad[self.sda]
        ps, pd = self.prev_scl, self.prev_sda
        if ps == 1 and scl == 1 and pd != sda:
            if sda == 0:
                self.events.append((c, "START"))
                if self.active:
                    self.errors.append(f"{c}: repeated START")
                self.active, self.cur, self.bit, self.shift = True, [], 0, 0
                self.addressed = False
            else:
                self.events.append((c, "STOP"))
                if self.active:
                    self.transactions.append(self.cur)
                self.active = False
        elif self.active and ps == 0 and scl == 1:
            if self.bit < 8:
                self.shift = (self.shift << 1) | sda
            self.bit += 1
        elif self.active and ps == 1 and scl == 0:
            if self.bit == 8:
                byte = self.shift & 0xFF
                self.cur.append(byte)
                idx = len(self.cur) - 1
                if idx == 0:
                    self.addressed = (byte >> 1) == self.address and not (byte & 1)
                ack = self.addressed and idx != self.nack_at
                if ack:
                    self.sim.set_external(self.sda, 0, c + 1)
                    self.acking = True
                self.events.append((c, "ACK" if ack else "NACK"))
            elif self.bit == 9:
                if self.acking:
                    self.sim.set_external(self.sda, 1, c + 1)
                    self.acking = False
                if self.stretch:
                    self.sim.set_external(self.scl, 0, c + 1)
                    self.sim.set_external(self.scl, 1, c + 1 + self.stretch)
                    self.events.append((c, "STRETCH"))
                self.bit, self.shift = 0, 0
        self.prev_scl, self.prev_sda = scl, sda


@dataclass
class I2cRegisters(Device):
    """I2C target with 256 registers, as in most sensors and small EEPROMs: the first byte
    written sets the register pointer, further bytes are stored, and a read returns registers
    from the pointer on until the master answers with a NACK. The pointer moves on after each
    byte. Accepts repeated STARTs. `nack_at` NACKs the n-th byte written to it after the
    address (0 = the pointer), and `stretch` holds SCL low after every SCL fall."""

    scl: int
    sda: int
    address: int = 0x50
    nack_at: Optional[int] = None
    stretch: int = 0
    regs: List[int] = field(default_factory=lambda: [(7 * i + 3) & 0xFF for i in range(256)])
    log: List[str] = field(default_factory=list)

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = (sim.pad[self.scl], sim.pad[self.sda])
        self.mode, self.bit, self.shift, self.count, self.ptr = "idle", 0, 0, 0, 0

    def _sda(self, c: int, level: int) -> None:
        self.sim.set_external(self.sda, level, c + 1)

    def on_cycle(self, c: int) -> None:
        scl, sda = self.sim.pad[self.scl], self.sim.pad[self.sda]
        (ps, pd), self.prev = self.prev, (scl, sda)
        if ps == 1 and scl == 1 and sda != pd:
            self.log.append("START" if sda == 0 else "STOP")
            self.mode, self.bit, self.shift = ("address" if sda == 0 else "idle"), 0, 0
        elif self.mode != "idle" and ps == 0 and scl == 1:
            self.bit += 1
            if self.bit <= 8:
                self.shift = (self.shift << 1 | sda) & 0xFF
            else:
                self.master_ack = sda == 0
        elif self.mode != "idle" and ps == 1 and scl == 0:
            if self.stretch:
                self.sim.set_external(self.scl, 0, c + 1)
                self.sim.set_external(self.scl, 1, c + 1 + self.stretch)
            self._fall(c)

    def _fall(self, c: int) -> None:
        if self.mode == "send":
            if self.bit == 9:
                self.log.append("ACK" if self.master_ack else "NACK")
                if not self.master_ack:
                    self.mode = "idle"
                    return
                self.bit = 0
            if self.bit == 0:
                self.out = self.regs[self.ptr]
                self.ptr = (self.ptr + 1) & 0xFF
                self.log.append(f"send {self.out:02X}")
            self._sda(c, 1 if self.bit == 8 else self.out >> (7 - self.bit) & 1)
        elif self.bit == 8:                                  # a byte from the master
            if self.mode == "address":
                self.reading = bool(self.shift & 1)
                ok = self.shift >> 1 == self.address
                self.log.append(f"address {self.shift >> 1:02X} {'read' if self.reading else 'write'}")
                self.count = 0
            else:
                ok = self.count != self.nack_at
                self.log.append(f"byte {self.shift:02X}")
                if ok and self.count == 0:
                    self.ptr = self.shift
                elif ok:
                    self.regs[self.ptr] = self.shift
                    self.ptr = (self.ptr + 1) & 0xFF
                self.count += 1
            if ok:
                self._sda(c, 0)
            else:
                self.mode = "idle"
        elif self.bit == 9:                                  # the end of our ACK
            self.bit, self.shift = 0, 0
            self._sda(c, 1)
            if self.mode == "address":
                self.mode = "send" if self.reading else "receive"
                if self.reading:
                    self._fall(c)


def i2c_timing(trace: Sequence[Tuple[int, int, int]], scl: int, sda: int):
    """Measure I2C timing from the pad trace: SCL low and high widths, SCL period (rise to
    rise), START hold, STOP setup, bus-free time and data setup (an SDA change while SCL is
    low to the next SCL rise). Returns a dict of minimum values (cycles)."""
    edges = sorted((c, p, v) for (c, p, v) in trace if p in (scl, sda))
    lvl = {scl: 1, sda: 1}
    last = {(scl, 0): None, (scl, 1): None, (sda, 0): None, (sda, 1): None}
    low, high, hold, setup, buf, period, dsetup = [], [], [], [], [], [], []
    sda_change = None
    last_start = last_stop = None
    for c, p, v in edges:
        if p == scl:
            if v == 1 and last[(scl, 0)] is not None:
                low.append(c - last[(scl, 0)])
            if v == 1 and last[(scl, 1)] is not None:
                period.append(c - last[(scl, 1)])
            if v == 1 and sda_change is not None:
                dsetup.append(c - sda_change)
                sda_change = None
            if v == 0 and last[(scl, 1)] is not None:
                high.append(c - last[(scl, 1)])
            if v == 0 and last_start is not None:
                hold.append(c - last_start)
                last_start = None
        else:
            if lvl[scl] == 0:
                sda_change = c
            if lvl[scl] == 1 and v == 0:
                last_start = c
                if last_stop is not None:
                    buf.append(c - last_stop)
            if lvl[scl] == 1 and v == 1:
                last_stop = c
                if last[(scl, 1)] is not None:
                    setup.append(c - last[(scl, 1)])
        lvl[p] = v
        last[(p, v)] = c
    m = lambda xs: min(xs) if xs else None
    return {"low": m(low), "high": m(high), "period": m(period), "start_hold": m(hold),
            "stop_setup": m(setup), "bus_free": m(buf), "data_setup": m(dsetup)}



def i2c_conditions(trace: Sequence[Tuple[int, int, int]], scl: int, sda: int) -> List[str]:
    """The START and STOP conditions on the bus, in order: every SDA change while SCL is high.
    A change of both lines in the same cycle counts SCL first."""
    level = {scl: 1, sda: 1}
    out: List[str] = []
    for c, p, v in sorted((c, p, v) for (c, p, v) in trace if p in (scl, sda)):
        if p == sda and level[scl] == 1 and v != level[sda]:
            out.append("START" if v == 0 else "STOP")
        level[p] = v
    return out


class I2cMaster(Device):
    """I2C master as a peer model, on open-drain SCL/SDA driven through the external
    levels, so a target pulling a line low wins. Sends each transaction (address byte, then
    data bytes), reads the ACK of each byte, stops a transaction at its first NACK, and ends
    with a STOP, or with a repeated START when `repeated` is set and another transaction
    follows. SCL is low for `low` cycles and high for `high` cycles; after releasing SCL it
    waits until the pad is high (clock stretching). SDA changes `hold` cycles after each SCL
    fall (0 is allowed: both lines change in the same cycle). `acks` records, per transaction,
    the SDA level of each ACK clock (0 = ACK) of the bytes sent. An entry of None instead of a
    byte reads one: the master ACKs it unless it is the transaction's last entry. `reads`
    records the bytes read, per transaction."""

    def __init__(self, scl: int, sda: int, transactions: Sequence[Sequence[int]], low: int,
                 high: int, hold: int = 8, start: int = 20, gap: int = 200,
                 repeated: bool = False):
        self.scl, self.sda = scl, sda
        self.transactions = [list(t) for t in transactions]
        self.low, self.high, self.hold = low, high, hold
        self.start, self.gap, self.repeated = start, gap, repeated
        self.acks: List[List[int]] = []
        self.reads: List[List[int]] = []
        self.done: Optional[int] = None

    def attach(self, sim) -> None:
        super().attach(sim)
        self.now = 0
        self._gen = self._run()
        self._wait = next(self._gen)

    def _drive(self, pin: int, level: int, at: int) -> None:
        self.sim.set_external(pin, level, at)

    def _scl_high(self) -> bool:
        return self.sim.pad[self.scl] == 1

    def _clock(self, bit: int):
        """One SCL clock from a high SCL: fall, SDA := bit after the hold, release, wait for
        the pad to rise, stay high. Leaves SCL high; returns the SDA level at the end."""
        fall = self.now + 1
        self._drive(self.scl, 0, fall)
        self._drive(self.sda, bit, fall + self.hold)
        yield fall + self.low - 1
        self._drive(self.scl, 1, self.now + 1)
        yield self._scl_high
        yield self.now + self.high - 1
        return self.sim.pad[self.sda]

    def _run(self):
        yield self.start
        n = len(self.transactions)
        for k, data in enumerate(self.transactions):
            self._drive(self.sda, 0, self.now + 1)            # START (SCL is high)
            yield self.now + self.high
            acks: List[int] = []
            reads: List[int] = []
            for i, byte in enumerate(data):
                if byte is None:
                    value = 0
                    for _ in range(8):
                        value = value << 1 | (yield from self._clock(1))
                    reads.append(value)
                    yield from self._clock(int(i == len(data) - 1))
                    continue
                for j in range(8):
                    yield from self._clock((byte >> (7 - j)) & 1)
                acks.append((yield from self._clock(1)))      # release SDA for the ACK
                if acks[-1]:
                    break
            self.acks.append(acks)
            self.reads.append(reads)
            if self.repeated and k + 1 < n:                   # repeated START next
                yield from self._clock(1)
                continue
            yield from self._clock(0)                         # STOP: SDA rises, SCL high
            self._drive(self.sda, 1, self.now + 1)
            yield self.now + self.gap
        self.done = self.now
        yield None

    def on_cycle(self, c: int) -> None:
        self.now = c
        while self._wait is not None:
            w = self._wait
            if callable(w):
                if not w():
                    return
            elif c < w:
                return
            self._wait = next(self._gen)

    def next_event(self, c: int) -> Optional[int]:
        w = self._wait
        return w if isinstance(w, int) and w > c else None


class OpenDrainBus(Device):
    """Board wiring for open-drain lines: each line joins several pins, and each pin sees,
    one cycle later, the wired-AND of what the other pins drive (low or released)."""

    def __init__(self, lines: Sequence[Sequence[int]]):
        self.lines = [list(line) for line in lines]

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = {p: 1 for line in self.lines for p in line}

    def _pulls(self, p: int) -> bool:
        return bool(self.sim.oe[p]) and self.sim.out[p] == 0

    def on_cycle(self, c: int) -> None:
        for line in self.lines:
            for p in line:
                v = 0 if any(self._pulls(q) for q in line if q != p) else 1
                if v != self.prev[p]:
                    self.sim.set_external(p, v, c + 1)
                    self.prev[p] = v


def spi_master_stimulus(sck: int, mosi: int, cs: int, data: Sequence[int], half: int,
                        setup: int, start: int = 20, gap: int = 50, mode: int = 0):
    """SPI master as stimulus, in any mode (CPOL = mode >> 1, CPHA = mode & 1). SCK idles at
    CPOL. CS falls, the first leading edge comes `setup` cycles later and each SCK phase
    lasts `half` cycles. CPHA = 0: MOSI bit 7 goes out with CS and later bits on trailing
    edges, and the master samples on leading edges. CPHA = 1: each MOSI bit goes out on a
    leading edge and the master samples on trailing edges. Returns the edges and, per byte,
    the cycles at which the master samples MISO."""
    cpol, cpha = mode >> 1, mode & 1
    edges: List[Tuple[int, int, int]] = []
    samples: List[List[int]] = []
    t = start
    mosi_level = 1

    def put(c, bit):
        nonlocal mosi_level
        if bit != mosi_level:
            edges.append((c, mosi, bit))
            mosi_level = bit

    for byte in data:
        edges.append((t, cs, 0))
        r = []
        bits = [(byte >> (7 - k)) & 1 for k in range(8)]
        if cpha == 0:
            put(t, bits[0])
        lead = t + setup
        for k in range(8):
            edges.append((lead, sck, 1 - cpol))
            trail = lead + half
            edges.append((trail, sck, cpol))
            if cpha == 0:
                r.append(lead)
                if k < 7:
                    put(trail, bits[k + 1])
            else:
                put(lead, bits[k])
                r.append(trail)
            lead = trail + half
        t = lead
        edges.append((t, cs, 1))
        samples.append(r)
        t += gap
    return edges, samples


class Wire(Device):
    """Copies pad levels from one pin to another one cycle later (board wiring)."""

    def __init__(self, pairs: Sequence[Tuple[int, int]]):
        self.pairs = list(pairs)

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = {a: sim.pad[a] for a, _ in self.pairs}
        for a, b in self.pairs:
            sim.ext[b] = sim.pad[a]
            sim.pad[b] = sim.pad[a]

    def on_cycle(self, c: int) -> None:
        for a, b in self.pairs:
            v = self.sim.pad[a]
            if v != self.prev[a]:
                self.sim.set_external(b, v, c + 1)
                self.prev[a] = v
