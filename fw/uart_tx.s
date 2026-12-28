; UART transmitter, 8N1, LSB first.
; Host setup: P = bit period in cycles (e.g. 6250 for 9600 baud at 60 MHz).
; P is 16 bits, so one step per bit reaches down to 916 baud at 60 MHz. The SLOW
; build (-D SLOW=1, or fw.load("uart_tx", SLOW=1)) takes four steps per bit and
; P = a quarter of the bit period: 300 baud is P = 50,000.
; Pins: Tiny Tapeout's recommended Pmod pinout for UART on the uio header, top
; row by default (TXD = uio[1]); -D ROW=1 moves it to the bottom row (uio[5]).
; Host interface: write bytes to the TX FIFO; each becomes one frame.
; Back-to-back bytes are sent with no gap; after idle the start bit follows
; 2 cycles after the byte arrives.

.equ SLOW 0
.equ ROW 0
.if ROW
.pin tx B5
.else
.pin tx B1
.endif

        SET   tx, 1              ; line idles high
        SHIFT out, lsb, 8        ; LSB first, 8 data bits
top:    PULL  block              ; next byte -> OSR
        ADDT  2, now             ; T := max(T, now + 2): never before the previous stop bit ends
        OUT   tx, 0 @T+0         ; start bit
bit:    ADDT  P                  ; T += B
.if SLOW
        ADDT  P                  ; SLOW: P is a quarter of the bit period
        ADDT  P
        ADDT  P
.endif
        OUT   tx, OSR @T+0       ; data bit, consumes one OSR bit
        JMP   !OSRE, bit         ; 8 data bits
        ADDT  P
.if SLOW
        ADDT  P                  ; SLOW: P is a quarter of the bit period
        ADDT  P
        ADDT  P
.endif
        OUT   tx, 1 @T+0         ; stop bit
        ADDT  P                  ; T = end of stop bit
.if SLOW
        ADDT  P                  ; SLOW: P is a quarter of the bit period
        ADDT  P
        ADDT  P
.endif
        JMP   top
