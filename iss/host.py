"""A host for a running simulation: SPI transactions, as docs/host-interface.md has them, take
their time on the wire and then act on the Event Machines. It covers what changes a program
mid-run: program words, CTRL, P, the shift configuration and the TX FIFOs. Bytes the engines
push are in `rx`. A transaction acts when it ends, where the chip acts byte by byte."""

from __future__ import annotations

from typing import List, Sequence

from .sim import EMState, Sim

KEPT = ("P", "OUT_MSB", "OUT_N", "AUTOPULL", "IN_MSB", "IN_N", "AUTOPUSH", "tx", "rx")


class Host:
    def __init__(self, bit: int = 8, **sim):
        """`bit` is core cycles per SCK cycle. Both engines start stopped, with no program."""
        self.sim, self.bit = Sim([[0], [0]], **sim), bit
        for em in self.sim.ems:
            em.halted = True

    @property
    def now(self) -> int:
        return self.sim.c

    @property
    def rx(self) -> List[List[int]]:
        return self.sim.host_rx

    def wait(self, cycles: int) -> None:
        self.sim.run(self.sim.c + cycles)

    def write(self, transaction: Sequence[int]) -> None:
        self.wait(8 * self.bit * len(transaction))
        command, address, *data = transaction
        assert command == 0, "only writes"
        for i, b in enumerate(data):
            a = address if address & 0xEF == 0x86 else address + i
            if a < 0x80:
                words = self.sim.ems[a >> 6].program
                n, high = a >> 1 & 31, a & 1
                words[n] = b << 8 | words[n] & 0xFF if high else words[n] & 0xFF00 | b
            elif a < 0xA0:
                self._engine(a >> 4 & 1, a & 15, b)
            else:
                raise NotImplementedError(f"register {a:#04x}")

    def _engine(self, i: int, reg: int, b: int) -> None:
        em = self.sim.ems[i]
        if reg == 0:                                       # CTRL: 0 is the reset state, 1 runs
            new = EMState(program=em.program, **{k: getattr(em, k) for k in KEPT})
            new.T, new.OSR_COUNT = self.sim.counter(self.sim.c), new.out_w
            new.halted = not b & 1
            self.sim.ems[i] = new
            self.sim.decoded[i] = [self.sim.isa.decode(w, self.sim.strict) for w in new.program]
        elif reg in (2, 3):
            em.P = em.P & 0xFF00 | b if reg == 2 else em.P & 0xFF | b << 8
        elif reg == 4:
            em.OUT_N, em.OUT_MSB, em.AUTOPULL = b & 15, b >> 4 & 1, b >> 5 & 1
        elif reg == 5:
            em.IN_N, em.IN_MSB, em.AUTOPUSH = b & 15, b >> 4 & 1, b >> 5 & 1
        elif reg == 6:
            assert len(em.tx) < self.sim.isa.fifo_depth, "a byte written to a full TX FIFO is lost"
            em.tx.append(b)
        else:
            raise NotImplementedError(f"engine register {reg}")
