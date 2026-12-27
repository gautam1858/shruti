; WS2812B ("NeoPixel") LED driver: each bit is a high pulse, short for 0 and long for 1.
; Written after the RTL was finished (commit 733f9ab): no hardware knows this protocol.
; The two generations of the part have limits that no single waveform meets, so there are two
; builds. High is P for a 0 and 2P for a 1 in both; the rest of the bit is low:
;   default   current parts (datasheet V3 and later): low for at least 2P, bit 4P. P = 0.32 us
;             gives 0.32 or 0.64 us high (limits 0.22-0.38, 0.58-1.0) and 0.96 or 0.64 us
;             low (0.58-1.0). P = 16 at 50 MHz, 19 at 60 MHz. Reset: low for 280 us.
;   -D OLD=1  original parts: low for at least P, bit 3P. P = 0.40 us gives 0.40 or 0.80 us
;             high and 0.80 or 0.40 us low, all within the +-0.15 us allowed. P = 20 at
;             50 MHz, 24 at 60 MHz. Reset: low for 50 us.
; Host interface: colour bytes (green, red, blue per LED) in the TX FIFO, sent MSB first.
; While the FIFO is empty the line rests low: keep the FIFO fed inside a frame, and leave it
; empty for the reset time to latch the colours.
; Pin: B1 by default (the Pmod UART TXD position); -D ROW=1 uses B5. 13 words, 12 with OLD.

.equ OLD 0
.equ ROW 0
.if ROW
.pin dout B5
.else
.pin dout B1
.endif

        SET   dout, 0
        SHIFT out, msb, 8
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3): never before the last bit ends
bit:    OUT   dout, 1 @T+0       ; every bit starts high
        ADDT  P
        OUT   dout, OSR @T+0     ; a 1 stays high for a second P
        ADDT  P
        OUT   dout, 0 @T+0
        ADDT  P
.if !OLD
        ADDT  P
.endif
        JMP   !OSRE, bit         ; T = end of the bit
        JMP   top
