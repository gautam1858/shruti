"""The other end of a low-speed USB cable: a PC with its host controller, for the programs in
fw/usb_ls_rx.s and fw/usb_ls_tx.s. It enumerates the device as an operating system does and then
polls endpoint 1. It shares no code with fw/host.py: packets are built and checked bit by bit,
with the CRCs as polynomial divisions."""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from iss import Device

J, K, SE0 = (0, 1), (1, 0), (0, 0)              # (D+, D-) at low speed
PIDS = {"OUT": 0b0001, "IN": 0b1001, "SETUP": 0b1101, "DATA0": 0b0011, "DATA1": 0b1011,
        "ACK": 0b0010, "NAK": 0b1010, "STALL": 0b1110}


def _lsb(value: int, n: int) -> List[int]:
    return [value >> i & 1 for i in range(n)]


def _crc(bits: Sequence[int], poly: Sequence[int]) -> List[int]:
    """The CRC of the USB specification, 8.3.5, in the order in which it is sent: register of 1s,
    and the remainder inverted. `poly` is without its leading 1."""
    reg = [1] * len(poly)
    for b in bits:
        feed = reg[0] ^ b
        reg = [r ^ (feed & p) for r, p in zip(reg[1:] + [0], poly)]
    return [1 - r for r in reg]


CRC5 = [0, 0, 1, 0, 1]
CRC16 = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1]


def packet_bits(name: str, body: Sequence[int] = (), crc: Sequence[int] = ()) -> List[int]:
    pid = _lsb(PIDS[name], 4)
    return [0] * 7 + [1] + pid + [1 - b for b in pid] + list(body) + list(crc)


def token(name: str, address: int, endpoint: int) -> List[int]:
    body = _lsb(address, 7) + _lsb(endpoint, 4)
    return packet_bits(name, body, _crc(body, CRC5))


def data(name: str, payload: Sequence[int]) -> List[int]:
    body = [b for x in payload for b in _lsb(x, 8)]
    return packet_bits(name, body, _crc(body, CRC16))


def line_states(bits: Sequence[int]) -> List[Tuple[int, int]]:
    """Bit stuffing and NRZI, then SE0 for two bits and J for one."""
    out, state, ones = [], J, 0
    for b in bits:
        if b:
            ones += 1
        else:
            state, ones = (K if state == J else J), 0
        out.append(state)
        if ones == 6:
            state, ones = (K if state == J else J), 0
            out.append(state)
    return out + [SE0, SE0, J]


class UsbError(Exception):
    pass


class UsbPc(Device):
    """`rate` is the PC's bit rate; `polls` is how often it asks endpoint 1 for a report. The
    answer to a packet must start within `timeout` bit times of its end: a host may give up
    after 16 and must after 18. `damage` lists the numbers of the packets it sends with one bit
    turned over. After a run `done` says that everything came to an end, `reports` holds the
    reports, `turnaround` the device's answering times in bits, and `errors` what was wrong."""

    def __init__(self, dp: int, dm: int, hz: float, rate: float = 1.5e6, polls: int = 6,
                 timeout: float = 16, start: int = 600, frame: float = 1e-3,
                 damage: Sequence[int] = (), reset: float = 20e-6, want_reports: bool = True):
        self.dp, self.dm, self.bit, self.hz = dp, dm, hz / rate, hz
        self.nominal = hz / 1.5e6
        self.polls, self.timeout, self.start = polls, timeout, start
        self.frame, self.damage, self.reset = frame * hz, set(damage), reset
        self.want_reports = want_reports
        self.done = False
        self.reports: List[bytes] = []
        self.descriptors: dict = {}
        self.turnaround: List[float] = []
        self.errors: List[str] = []
        self.retries = 0
        self.naks = 0
        self.sent = 0
        self.log: List[str] = []

    def attach(self, sim) -> None:
        super().attach(sim)
        if (sim.pad[self.dp], sim.pad[self.dm]) != J:   # what the pull-up and pull-downs give
            raise ValueError("give the simulator initial levels of D+ = 0 and D- = 1")
        self.pads = J
        self.changes: List[Tuple[int, Tuple[int, int]]] = []
        self.wake = self.start
        self.busy_until = -1
        self.script = self._session()

    def on_cycle(self, c: int) -> None:
        now = (self.sim.pad[self.dp], self.sim.pad[self.dm])
        if now != self.pads:
            self.pads = now
            self.changes.append((c, now))
        if c <= self.busy_until and any(self.sim.oe[p] for p in (self.dp, self.dm)):
            self.errors.append(f"{c}: both ends drive the bus")
            self.busy_until = -1
        while not self.done and self.wake is not None and c >= self.wake:
            try:
                self.wake = next(self.script)
            except StopIteration:
                self.done = True
            except UsbError as e:
                self.errors.append(f"{c}: {e}")
                self.done = True

    def next_event(self, c: int) -> Optional[int]:
        return None if self.done else max(self.wake, c + 1)

    # -- the wire. These are generators: they yield the cycle at which to go on.

    def _drive(self, states: Sequence[Tuple[int, int]], at: float):
        for n, (p, m) in enumerate(states):
            c = round(at + n * self.bit)
            self.sim.set_external(self.dp, p, c)
            self.sim.set_external(self.dm, m, c)
        self.busy_until = round(at + len(states) * self.bit)
        return self.busy_until

    def _send(self, bits: Sequence[int]):
        bits = list(bits)
        if self.sent in self.damage:
            bits[-3] ^= 1
        self.sent += 1
        end = self._drive(line_states(bits), self.sim.c + 1)
        self.changes.clear()
        yield end
        self.changes.clear()
        self.end = end - self.bit                       # the change from SE0 to J

    def _receive(self):
        """The device's answer: (name, payload), or None if none came in time."""
        limit = math.ceil(self.end + self.timeout * self.bit)
        while not self.changes:
            if self.sim.c >= limit:
                return None
            yield min(limit, self.sim.c + 8)
        first, state = self.changes[0]
        gap = (first - self.end) / self.nominal
        self.turnaround.append(gap)
        if gap < 2:
            self.errors.append(f"{first}: answered after {gap:.1f} bit times")
        if state != K:
            raise UsbError(f"the answer starts with {state}")
        states, at = [], float(first)                   # sample each bit in the middle
        while True:
            yield math.ceil(at + self.nominal / 2)
            while len(self.changes) > 1 and self.changes[1][0] <= at + self.nominal / 2:
                self.changes.pop(0)
                at = float(self.changes[0][0])          # every edge sets the time again
            states.append(self.changes[0][1])
            at += self.nominal
            if len(states) >= 2 and states[-1] == J and states[-2] == SE0:
                break
            if len(states) > 160 or states[-1] == (1, 1):
                raise UsbError(f"not a packet: {states[-5:]}")
        rose, fell = at - self.nominal, None
        if states[-3] != SE0 or states[-4] == SE0:
            raise UsbError("SE0 is not two bits long")
        yield math.ceil(rose + self.nominal * 1.6)      # J for one bit, then nobody drives
        if any(self.sim.oe[p] for p in (self.dp, self.dm)):
            raise UsbError("the device does not let go of the bus")
        self.changes.clear()
        return self._decode(states[:-3])

    def _decode(self, states):
        bits, last, ones, stuffed = [], J, 0, False
        for s in states:
            b = int(s == last)
            last = s
            if ones == 6:
                if b:
                    raise UsbError("seven equal bits")
                ones = 0
                continue
            ones = ones + 1 if b else 0
            bits.append(b)
        if bits[:8] != [0] * 7 + [1] or len(bits) % 8:
            raise UsbError(f"bad SYNC or length: {bits}")
        pid = bits[8:12]
        if bits[12:16] != [1 - b for b in pid]:
            raise UsbError("bad PID")
        name = {v: k for k, v in PIDS.items()}.get(sum(b << i for i, b in enumerate(pid)))
        body = bits[16:]
        if name in ("DATA0", "DATA1"):
            if len(body) < 16 or _crc(body[:-16], CRC16) != body[-16:]:
                raise UsbError("bad CRC16")
            body = body[:-16]
        elif body or name not in ("ACK", "NAK", "STALL"):
            raise UsbError(f"{name} from a device")
        self.log.append(name)
        return name, bytes(sum(b << i for i, b in enumerate(body[k:k + 8]))
                           for k in range(0, len(body), 8))

    # -- transactions, with up to three tries each

    def _pause(self, bits: float = 3):
        yield math.ceil(self.sim.c + bits * self.bit)

    def _in(self, address: int, endpoint: int, toggle: int):
        for _ in range(3):
            yield from self._pause()
            yield from self._send(token("IN", address, endpoint))
            answer = yield from self._receive()
            if answer is None:
                self.retries += 1
                continue
            name, payload = answer
            if name == "NAK":
                self.naks += 1
                return None
            if name == "STALL":
                return "STALL"
            yield from self._pause()
            yield from self._send(packet_bits("ACK"))
            if name == f"DATA{toggle}":
                return payload
            self.retries += 1                           # sent again: its ACK was lost
        raise UsbError("no answer to IN")

    def _out(self, kind: str, address: int, toggle: int, payload: Sequence[int]):
        for _ in range(3):
            yield from self._pause()
            yield from self._send(token(kind, address, 0))
            yield from self._pause()
            yield from self._send(data(f"DATA{toggle}", payload))
            answer = yield from self._receive()
            if answer is not None and answer[0] == "ACK":
                return
            self.retries += 1
        raise UsbError(f"no ACK to {kind}")

    def _control(self, address: int, setup: Sequence[int], stall: bool = False):
        """A control transfer without a data stage from the PC."""
        yield from self._out("SETUP", address, 0, setup)
        want = setup[6] | setup[7] << 8
        got, toggle = b"", 1
        while setup[0] & 0x80 and len(got) < want:
            part = yield from self._in(address, 0, toggle)
            if part == "STALL":
                if stall:
                    return part
                raise UsbError("STALL")
            if part is None:
                continue
            got, toggle = got + part, 1 - toggle
            if len(part) < 8:
                break
        if setup[0] & 0x80:
            yield from self._out("OUT", address, 1, b"")
        else:
            while (yield from self._in(address, 0, 1)) != b"":
                pass
        return got

    def _idle(self):
        """The rest of the frame, then the end of packet that starts the next one."""
        yield math.ceil(max(self.sim.c + 1, self.next_frame))
        self._drive([SE0, SE0, J], self.sim.c + 1)
        self.next_frame += self.frame
        yield self.busy_until

    def _session(self):
        self.next_frame = self.sim.c + self.frame
        n = max(3, round(self.reset * self.hz / self.bit))
        yield self._drive([SE0] * n + [J], self.sim.c + 1)
        self.changes.clear()
        yield from self._idle()
        first = yield from self._control(0, bytes([0x80, 6, 0, 1, 0, 0, 8, 0]))
        if len(first) != 8 or first[:2] != b"\x12\x01" or first[7] != 8:
            raise UsbError(f"device descriptor starts with {first.hex()}")
        yield from self._idle()
        yield from self._control(0, bytes([0, 5, 5, 0, 0, 0, 0, 0]))
        yield from self._idle()
        yield from self._idle()
        d = self.descriptors
        d["device"] = yield from self._control(5, bytes([0x80, 6, 0, 1, 0, 0, 18, 0]))
        head = yield from self._control(5, bytes([0x80, 6, 0, 2, 0, 0, 9, 0]))
        total = head[2] | head[3] << 8
        yield from self._idle()
        d["configuration"] = yield from self._control(5, bytes([0x80, 6, 0, 2, 0, 0, total, 0]))
        if (yield from self._control(5, bytes([0x80, 6, 0, 3, 0, 0, 255, 0]), stall=True)) != "STALL":
            raise UsbError("a string descriptor that the device descriptor does not name")
        yield from self._control(5, bytes([0, 9, head[5], 0, 0, 0, 0, 0]))
        yield from self._idle()
        yield from self._control(5, bytes([0x21, 10, 0, 0, 0, 0, 0, 0]))
        size = d["configuration"][25] | d["configuration"][26] << 8
        d["report"] = yield from self._control(5, bytes([0x81, 6, 0, 0x22, 0, 0, size, 0]))
        toggle = 0
        for _ in range(self.polls):
            yield from self._idle()
            got = yield from self._in(5, 1, toggle)
            if got is not None:
                self.reports.append(got)
                toggle = 1 - toggle
