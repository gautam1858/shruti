; Wiegand output (door-access card readers): two lines that rest high; a bit is one low pulse,
; on D0 for a 0 and on D1 for a 1. Written after the RTL was finished.
; Host setup: P = the pulse width. A bit takes 20P, so P = 3000 at 60 MHz (2500 at 50 MHz)
; gives 50 us pulses every 1 ms, the usual values. The limits quoted from SIA AC-01 are
; 20-100 us and 0.2-20 ms.
; Host interface: 13-bit words, low byte first, sent MSB first; two words make the 26-bit
; card format (fw.host.wiegand26). Pins: D0 = B0, D1 = B1; -D ROW=1 uses B4, B5. 15 words.

.equ ROW 0
.if ROW
.pin d0 B4
.pin d1 B5
.else
.pin d0 B0
.pin d1 B1
.endif

        SET   d0, 1
        SET   d1, 1
        SHIFT out, msb, 13
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3): the last gap is always kept
bit:    OUT   d1, ~OSR @T+0      ; a 1 pulls D1 low
        OUT   d0, OSR @T+0       ; a 0 pulls D0 low
        ADDT  P
        OUT   d1, 1 @T+0
        OUT   d0, 1 @T+0
        SET   X, 18
gap:    ADDT  P
        JMP   X--, gap
        JMP   !OSRE, bit
        JMP   top
