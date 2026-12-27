; Fault injection: one short low pulse on a line, timed from its next falling edge, while the
; other engine is using the line. For showing that Watch catches a fault, or how a receiver
; copes with one. Written after the RTL was finished.
; Host setup: P = the delay in cycles from the falling edge as seen inside the chip (2 cycles
; after the pin) to the pulse; any byte in the TX FIFO arms one pulse. Aim it at a time when
; the line is high: it drives the line low for WIDTH cycles and then high again.
; WIDTH: 1-63 cycles, 8 by default (160 ns at 50 MHz). Pin: B1, the UART TXD; -D ROW=1 uses
; B5. 6 words.

.equ WIDTH 8
.equ ROW 0
.if ROW
.pin line B5
.else
.pin line B1
.endif

top:    PULL  block
        WAIT  line, fall
        ADDT  P
        OUT   line, 0 @T+0
        OUT   line, 1 @T+WIDTH
        JMP   top
