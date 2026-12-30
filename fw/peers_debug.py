"""Debug targets for the programs in fw/jtag.s and fw/swd.s: a chain of JTAG TAPs and an SWD
debug port with a memory behind it. They share no code with fw/host.py."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from iss import Device

# IEEE 1149.1, figure 6-1: state -> (next with TMS = 0, next with TMS = 1)
TAP = {
    "Reset": ("Idle", "Reset"), "Idle": ("Idle", "SelectDR"),
    "SelectDR": ("CaptureDR", "SelectIR"), "CaptureDR": ("ShiftDR", "Exit1DR"),
    "ShiftDR": ("ShiftDR", "Exit1DR"), "Exit1DR": ("PauseDR", "UpdateDR"),
    "PauseDR": ("PauseDR", "Exit2DR"), "Exit2DR": ("ShiftDR", "UpdateDR"),
    "UpdateDR": ("Idle", "SelectDR"),
    "SelectIR": ("CaptureIR", "Reset"), "CaptureIR": ("ShiftIR", "Exit1IR"),
    "ShiftIR": ("ShiftIR", "Exit1IR"), "Exit1IR": ("PauseIR", "UpdateIR"),
    "PauseIR": ("PauseIR", "Exit2IR"), "Exit2IR": ("ShiftIR", "UpdateIR"),
    "UpdateIR": ("Idle", "SelectDR"),
}


class Tap:
    """One TAP: an instruction register of `size` bits, an IDCODE and data registers by
    instruction, each (length, value). Any other instruction selects BYPASS."""

    def __init__(self, size: int, idcode: int, idcode_instruction: int,
                 registers: Optional[Dict[int, Tuple[int, int]]] = None):
        self.size, self.idcode_instruction = size, idcode_instruction
        self.registers = {idcode_instruction: (32, idcode), **(registers or {})}
        self.instruction = idcode_instruction
        self.shift: List[int] = []

    def capture(self, ir: bool):
        n, value = (self.size, 1) if ir else self.registers.get(self.instruction, (1, 0))
        self.shift = [value >> i & 1 for i in range(n)]

    def update(self, ir: bool):
        value = sum(b << i for i, b in enumerate(self.shift))
        if ir:
            self.instruction = value
        elif self.instruction in self.registers and self.instruction != self.idcode_instruction:
            self.registers[self.instruction] = (len(self.shift), value)


class JtagChain(Device):
    """TAPs in series, the first one next to TDI. TMS and TDI must be still for `setup` cycles
    before and `hold` cycles after each rise of TCK; TDO changes `delay` cycles after a fall and
    is released (reads 1) outside the shift states."""

    def __init__(self, tms: int, tdi: int, tdo: int, tck: int, taps: Sequence[Tap],
                 setup: int = 2, hold: int = 2, delay: int = 1):
        self.pins, self.tdo, self.taps = (tms, tdi, tck), tdo, list(taps)
        self.setup, self.hold, self.delay = setup, hold, delay
        self.state = "PauseIR"                          # anything: the host must reset it
        self.states: List[str] = []
        self.errors: List[str] = []

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = [sim.pad[p] for p in self.pins]
        self.moved = self.rose = -10**9

    def on_cycle(self, c: int) -> None:
        now = [self.sim.pad[p] for p in self.pins]
        prev, self.prev = self.prev, now
        if now[:2] != prev[:2]:
            self.moved = c
            if c - self.rose < self.hold:
                self.errors.append(f"{c}: TMS or TDI changes {c - self.rose} cycles after TCK rises")
        if now[2] == prev[2]:
            return
        if now[2] == 0:
            shifting = self.state in ("ShiftDR", "ShiftIR")
            self.sim.set_external(self.tdo, self.taps[-1].shift[0] if shifting else 1, c + self.delay)
            if self.state in ("UpdateDR", "UpdateIR"):
                for t in self.taps:
                    t.update(self.state == "UpdateIR")
            return
        self.rose = c
        if c - self.moved < self.setup:
            self.errors.append(f"{c}: TMS or TDI set up for {c - self.moved} cycles")
        tms, bit, _ = now
        if self.state in ("CaptureDR", "CaptureIR"):
            for t in self.taps:
                t.capture(self.state == "CaptureIR")
        elif self.state in ("ShiftDR", "ShiftIR"):
            for t in self.taps:
                t.shift.append(bit)
                bit = t.shift.pop(0)
        self.state = TAP[self.state][tms]
        self.states.append(self.state)
        if self.state == "Reset":
            for t in self.taps:
                t.instruction = t.idcode_instruction


class SwdTarget(Device):
    """A debug port and one memory access port (ADIv5): DPIDR, CTRL/STAT, SELECT and RDBUFF, and
    CSW, TAR and DRW with `memory`. Reads of the access port are posted: the value comes with
    the next one or in RDBUFF. `busy` lists the numbers of the transfers answered with WAIT.
    It changes SWDIO `delay` cycles after SWCLK rises. `errors` says when both ends drove the
    line, or the host did not when it had to."""

    IDR = 0x2BA01477

    def __init__(self, swdio: int, swclk: int, memory: Optional[Dict[int, int]] = None,
                 delay: int = 1, busy: Sequence[int] = ()):
        self.dio, self.clk, self.delay, self.busy = swdio, swclk, delay, set(busy)
        self.memory = dict(memory or {})
        self.ctrl, self.select, self.csw, self.tar, self.posted = 0, 0, 0x23000052, 0, 0
        self.log: List[tuple] = []
        self.errors: List[str] = []
        self.transfers = 0
        self.ones = 0
        self.alive = False                              # after a line reset
        self.bits: Optional[List[int]] = None
        self.phase, self.plan = "request", []

    def attach(self, sim) -> None:
        super().attach(sim)
        self.prev = sim.pad[self.clk]
        self.mine = False

    def _put(self, c: int, level: Optional[int]):
        self.mine = level is not None
        self.sim.set_external(self.dio, 1 if level is None else level, c + self.delay)

    def on_cycle(self, c: int) -> None:
        clk = self.sim.pad[self.clk]
        if self.mine and self.sim.oe[self.dio] and not self.clash:
            self.clash = True
            self.errors.append(f"{c}: both ends drive SWDIO")
        if clk == self.prev:
            return
        self.prev = clk
        if clk == 0:
            return
        self.clash = False
        level = self.sim.pad[self.dio]
        self.ones = self.ones + 1 if level and not self.mine else 0
        if self.ones >= 50:
            self.alive, self.phase, self.bits, self.fresh = True, "request", None, True
            return
        if not self.alive:
            return
        if self.phase == "answer":                      # the host has just read a bit
            if self.plan:
                return self._put(c, self.plan.pop(0))
            self._put(c, None)
            self.phase = self.next_phase
            self.skip = 1                               # the turnaround
            return
        if self.skip:
            self.skip -= 1
            return
        if not self.sim.oe[self.dio]:
            self.errors.append(f"{c}: the host does not drive SWDIO")
        if self.phase == "request":
            if self.bits is None:
                if level == 0:
                    return
                self.bits = []
            self.bits.append(level)
            if len(self.bits) == 8:
                self._request(c)
        else:
            self.bits.append(level)
            if len(self.bits) == 33:
                value = sum(b << i for i, b in enumerate(self.bits[:32]))
                if sum(self.bits) % 2:
                    self.errors.append(f"{c}: parity of written data")
                self._write(value)
                self.phase, self.bits = "request", None

    skip = 0
    clash = False
    fresh = False

    def _request(self, c: int):
        start, ap, read, a2, a3, parity, stop, park = self.bits
        self.bits = None
        if (ap + read + a2 + a3) % 2 != parity or stop or not park:
            if not self.fresh:                          # else the change from JTAG to SWD
                self.errors.append(f"{c}: bad request")
            self.alive = False
            return
        self.ap, self.read, self.address = ap, read, a2 << 2 | a3 << 3
        if self.fresh and not (read and not ap and self.address == 0):
            self.errors.append(f"{c}: the first transfer must read DPIDR")
        self.fresh = False
        n, self.transfers = self.transfers, self.transfers + 1
        ok = n not in self.busy
        ack = [1, 0, 0] if ok else [0, 1, 0]
        self.next_phase = "request"
        if ok and read:
            value = self._read()
            data = [value >> i & 1 for i in range(32)]
            ack += data + [sum(data) & 1]
        elif ok:
            self.next_phase, self.bits = "data", []
        self.phase, self.plan = "answer", ack           # from the next rise on: a clock of turnaround

    def _memory(self) -> int:
        value = self.memory.get(self.tar, 0)
        self.tar += 4
        return value

    def _read(self) -> int:
        if not self.ap:
            value = {0: self.IDR, 4: self.ctrl | (self.ctrl & 0x50000000) << 1, 12: self.posted}.get(self.address, 0)
        else:
            value = self.posted
            self.posted = {0: self.csw, 4: self.tar}.get(self.address) if self.address != 12 else self._memory()
        self.log.append(("read", "AP" if self.ap else "DP", self.address, value))
        return value

    def _write(self, value: int):
        self.log.append(("write", "AP" if self.ap else "DP", self.address, value))
        if not self.ap:
            if self.address == 4:
                self.ctrl = value & 0x50000000
            elif self.address == 8:
                self.select = value
        elif self.address == 0:
            self.csw = value
        elif self.address == 4:
            self.tar = value
        elif self.address == 12:
            self.memory[self.tar] = value
            self.tar += 4
