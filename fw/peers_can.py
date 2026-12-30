"""A CAN bus with other nodes on it, for the programs in fw/can_rx.s and fw/can_tx.s.

The bus is 0 if anybody drives 0. Each node is a small CAN 2.0 controller with a clock of its
own: it synchronises on falling edges, by at most a fifth of a bit once a frame has started, takes
out the stuffed bits, checks form, stuffing and CRC, acknowledges, gives way in arbitration, and
answers anything wrong with an error flag, six 0s. It shares no code with fw/host.py."""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from iss import Device


def _remainder(bits: Sequence[int]) -> List[int]:
    """Division by x^15+x^14+x^10+x^8+x^7+x^4+x^3+1, on lists of bits."""
    poly = [1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1]
    work = list(bits) + [0] * 15
    for i in range(len(bits)):
        if work[i]:
            for k, p in enumerate(poly):
                work[i + k] ^= p
    return work[-15:]


class CanNode:
    def __init__(self, hz: float, rate: float, ppm: float = 0, sample: float = 0.8,
                 send: Sequence[Tuple[int, Sequence[int]]] = (), ack: bool = True):
        """`send` lists (cycle, frame bits before stuffing, up to the data) to send from that
        cycle on, as soon as the bus is free."""
        self.bit = hz / rate * (1 + ppm * 1e-6)
        self.sample = sample * self.bit
        self.queue = [(at, list(b)) for at, b in send]
        self.ack = ack
        self.received: List[Tuple[int, bool, bool, bytes]] = []
        self.sent: List[int] = []               # number of tries each frame of `send` took
        self.errors: List[str] = []
        self.drive, self.level = 1, 1
        self.start = 0.0                        # of the present bit
        self.sampled = False
        self.quiet = 11                         # 1s in a row; the bus is free after 11
        self.tries = 0
        self._idle()

    def _idle(self):
        self.frame: Optional[List[int]] = None  # destuffed bits of the present frame
        self.tail: List[int] = []
        self.run, self.last = 0, 1
        self.out: List[int] = []                # stuffed bits this node is sending
        self.flag = 0                           # bits of an error flag still to send
        self.ack_now = False

    # -- timing

    def next_event(self) -> int:
        return math.ceil(self.start + (self.bit if self.sampled else self.sample))

    def on_cycle(self, c: int, level: int) -> None:
        if level != self.level:
            self.level = level
            if level == 0 and self.drive == 1:
                self._edge(c)
        while self.next_event() <= c:
            if self.sampled:
                self.start += self.bit
                self.sampled = False
                self._begin(c)
            else:
                self.sampled = True
                self._sample(c, self.level)

    def _edge(self, c: int):
        if self.frame is None:                  # hard synchronisation
            self.start, self.sampled = float(c), False
            if self.quiet >= 11 and self.queue and c >= self.queue[0][0]:
                self._begin(c)                  # somebody else starts: join
            return
        off = c - self.start
        if off > self.bit / 2:
            off -= self.bit
        self.start += max(-0.2 * self.bit, min(0.2 * self.bit, off))

    def _begin(self, c: int):
        """What to drive in the bit that starts now."""
        if self.flag:
            self.flag -= 1
            self.drive = 0
        elif self.ack_now:
            self.ack_now, self.drive = False, 0
        elif self.out:
            self.drive = self.out.pop(0)
        elif self.frame is None and self.quiet >= 11 and self.queue and c >= self.queue[0][0]:
            self.out = self._stuffed(self.queue[0][1])
            self.tries += 1
            self.drive = self.out.pop(0)
        else:
            self.drive = 1

    @staticmethod
    def _stuffed(bits: Sequence[int]) -> List[int]:
        out: List[int] = []
        for b in list(bits) + _remainder(bits):
            out.append(b)
            same = out[-5:]
            if len(same) == 5 and len(set(same)) == 1:
                out.append(1 - b)
        return out

    # -- the protocol

    def _error(self, c: int, what: str):
        self.errors.append(f"{c}: {what}")
        self._idle()
        self.quiet, self.flag = 0, 6

    def _need(self) -> Optional[int]:
        """Bits from SOF to the end of the CRC, once the length is known."""
        f = self.frame
        ext = len(f) > 13 and f[13] == 1
        head = 39 if ext else 19
        if len(f) < head:
            return None
        n = f[head - 4] * 8 + f[head - 3] * 4 + f[head - 2] * 2 + f[head - 1]
        remote = f[32] if ext else f[12]
        return head + 15 + (0 if remote else 8 * min(n, 8))

    def _sample(self, c: int, level: int):
        self.quiet = self.quiet + 1 if level else 0
        if self.frame is None:
            if level == 0 and self.flag == 0 and self.was_free:
                self.frame, self.run, self.last = [0], 1, 0
                self.mine = self.drive == 0
            self.was_free = self.quiet >= 11
            return
        if self.mine and level != self.drive:
            f = len(self.frame)
            if self.drive == 1 and not self.tail and f <= (32 if f > 13 and self.frame[13] else 12):
                self.mine, self.out = False, []          # lost the arbitration: listen
            elif not (len(self.tail) == 1 and level == 0):
                return self._error(c, f"sent {self.drive}, read {level}")
        need = self._need()
        if need is None or len(self.frame) < need or self.run == 5:
            if self.run == 5:
                if level == self.last:
                    return self._error(c, "six equal bits")
                self.run = 1
            else:
                self.frame.append(level)
                self.run = self.run + 1 if level == self.last else 1
            self.last = level
            return
        self.tail.append(level)
        k = len(self.tail)
        good = _remainder(self.frame[:-15]) == self.frame[-15:]
        if k == 1:
            if level == 0:
                return self._error(c, "CRC delimiter is 0")
            self.ack_now = good and self.ack and not self.mine
        elif k == 2:
            self.acked = level == 0
        elif k == 3 and not good:
            return self._error(c, "wrong CRC")
        elif k == 3 and self.mine and not self.acked:
            return self._error(c, "not acknowledged")
        elif level == 0:
            return self._error(c, f"0 in bit {k - 3} of the end of frame")
        elif k == 9:                                     # valid for receivers one bit early
            f = self.frame
            ext = f[13] == 1
            number = lambda bits: int("".join(map(str, bits)) or "0", 2)
            if self.mine:
                self.queue.pop(0)
                self.sent.append(self.tries)
                self.tries = 0
            else:
                body = f[39 if ext else 19:-15]
                self.received.append((number(f[1:12] + f[14:32]) if ext else number(f[1:12]), ext,
                                      bool(f[32] if ext else f[12]),
                                      bytes(number(body[i:i + 8]) for i in range(0, len(body), 8))))
        elif k == 10:
            quiet = self.quiet
            self._idle()
            self.quiet = quiet
            self.was_free = False

    was_free = True
    mine = False
    acked = False


class CanBus(Device):
    """The wire: 0 if the chip's TX pin or any node drives 0. A transceiver delays the chip's TX
    pin by `delay` cycles on the way to the bus and the bus by as many on the way to RX. `noise`
    lists (cycle, cycles) in which something else holds the bus at 0."""

    def __init__(self, tx: int, rx: int, nodes: Sequence[CanNode], delay: int = 5,
                 noise: Sequence[Tuple[int, int]] = ()):
        self.tx, self.rx, self.nodes, self.delay = tx, rx, list(nodes), delay
        self.noise = list(noise)
        self.chip: List[Tuple[int, int]] = [(0, 1)]          # (cycle on the bus, level)
        self.level, self.seen = 1, 1
        self.log: List[Tuple[int, int]] = []                 # (cycle, level) of the bus

    def on_cycle(self, c: int) -> None:
        pad = self.sim.pad[self.tx]
        if pad != self.chip[-1][1]:
            self.chip.append((c + self.delay, pad))
        while len(self.chip) > 1 and self.chip[1][0] <= c:
            self.chip.pop(0)
        held = any(a <= c < a + n for a, n in self.noise)
        for n in self.nodes:                                 # each sees the bus as it was
            n.on_cycle(c, self.level)
        level = int(self.chip[0][1] and not held and all(n.drive for n in self.nodes))
        if level != self.level:
            self.level = level
            self.log.append((c, level))
            self.sim.set_external(self.rx, level, c + 1 + self.delay)

    def next_event(self, c: int) -> Optional[int]:
        times = [n.next_event() for n in self.nodes] + [t for t, _ in self.chip[1:]]
        times += [x for a, n in self.noise for x in (a, a + n)]
        if self.log and self.log[-1][0] == c:                # the nodes see a change next cycle
            times.append(c + 1)
        return min((max(t, c + 1) for t in times if t > c), default=None)
