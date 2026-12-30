; SWD master (Arm Serial Wire Debug), written after the RTL was finished: 4 clocks of SWCLK for
; every byte from the host.
; Host setup: P = half the SWCLK period in cycles.
; Host interface: a byte holds (drive, level) for 4 clocks, the first clock in bits 1..0 with
; `drive` in the lower one: 1 drives SWDIO to the level, and 0 lets go of it for the target, with
; the level then given as 1. For each byte one comes back with (drive, level seen) in the same
; places. SWCLK pauses low while the FIFO is empty, so the host can look at an ACK before it
; goes on. A transfer is 48 clocks, 12 bytes (fw.host.swd_request, swd_ack, swd_data, swd_value).
; Timing: SWDIO changes 8 cycles after SWCLK falls and is sampled when SWCLK rises, P after the
; fall. The target must have its level there 2 cycles before that.
; How it works: the ISA cannot branch on a data bit, so `drive` goes to a pin of its own and the
; program branches on that; the pin can also steer a level shifter.
; Pins: DIR = B1, SWDIO = B2, SWCLK = B3; -D ROW=1 uses B5..B7. SWDIO needs a pull-up. 26 words.

.equ ROW 0
.if ROW
.pin dir   B5
.pin swdio B6
.pin swclk B7
.else
.pin dir   B1
.pin swdio B2
.pin swclk B3
.endif

        SET   swclk, 0
        SET   dir, 0
        SET   swdio, 1, od       ; a 1 in open-drain mode drives nothing
        SHIFT out, lsb, 8
        SHIFT in, lsb, 8
top:    PULL  block
        ADDT  3, now
bit:    JMP   HIGH dir, was      ; T: SWCLK falls; DIR is still the last clock's
        OUT   dir, OSR @T+0
        IN    dir @T+3           ; (waits until it can be read)
        JMP   LOW dir, go
        SET   swdio, 1           ; start to drive
        JMP   go
was:    OUT   dir, OSR @T+0
        IN    dir @T+3
        JMP   HIGH dir, go
        SET   swdio, 1, od       ; let go
go:     OUT   swdio, OSR @T+8
        ADDT  P
        OUT   swclk, 1 @T+0
        IN    swdio @T+0         ; sample at the rising edge
        ADDT  P
        OUT   swclk, 0 @T+0
        JMP   !OSRE, bit
        PUSH  block
        JMP   top
