; JTAG master, written after the RTL was finished: 8 clocks of TCK for every word from the host.
; Host setup: P = half the TCK period in cycles.
; Host interface: a word is two bytes, low byte first, and holds (TMS, TDI) for 8 clocks, the
; first clock in bits 1..0 with TMS in the lower one (fw.host.jtag_bytes). For each word the 8
; levels of TDO come back as one byte, the first in bit 0. TCK pauses low while the FIFO is
; empty. The host walks the TAP's states and fills up to 8 clocks in Run-Test/Idle
; (fw.host.jtag_scan, jtag_tdo).
; Timing: TMS and TDI change 1 cycle after TCK falls, and TCK rises P after the fall. TDO is sampled at the rise,
; and must be there 2 cycles before it, the chip's input latency.
; Pins, the SPI row of the Pmod: TMS = B0, TDI = B1, TDO = B2, TCK = B3; -D ROW=1 uses B4..B7.
; 16 words.

.equ ROW 0
.if ROW
.pin tms B4
.pin tdi B5
.pin tdo B6
.pin tck B7
.else
.pin tms B0
.pin tdi B1
.pin tdo B2
.pin tck B3
.endif

        SET   tck, 0
        SET   tms, 1
        SHIFT out, lsb, 16
        SHIFT in, lsb, 8
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3)
bit:    OUT   tms, OSR @T+1      ; T: TCK falls. Its edge holds one of the two scheduler slots
        OUT   tdi, OSR @T+1      ; until T, so these come one cycle later
        ADDT  P
        OUT   tck, 1 @T+0
        IN    tdo @T+0           ; sample at the rising edge
        ADDT  P
        OUT   tck, 0 @T+0
        JMP   !OSRE, bit
        PUSH  block
        JMP   top
