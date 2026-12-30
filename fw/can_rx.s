; CAN 2.0 receiver, 125 kbit/s to 1 Mbit/s, written after the RTL was finished. It finds each
; bit from the edges, takes the stuffed bits out, and acknowledges a frame if the host says so.
; Host setup: none, P is not used. The timing is set at assembly, in core cycles
; (fw.host.can_build gives it for a rate); the default is 500 kbit/s at 60 MHz:
;   BIT  = the bit time;  TAIL = from the sample point to the end of the bit;
;   SP   = BIT - TAIL;    WIN  = a power of two between TAIL and BIT;  GAP = BIT - WIN;
;   QUIET = a power of two between 1 and 6 bit times: no edge for so long ends the frame.
; Host interface: the bits of a frame from SOF on without the stuffed ones, MSB first. Six 0s
; come before the SOF, so that with an 11-bit identifier the last CRC bit ends a byte. After
; the frame the bits left over come as one more byte, and SYNC flag 1 is set.
; Acknowledge: the host checks the CRC and, if it is right, writes any byte to the TX FIFO
; within one bit time of the last CRC bit's sample. The bit after the CRC delimiter, the ACK
; slot, is then driven low, and the program waits for the next frame. A host that is late must
; not write: the pulse would hit the next bit. A host that only listens writes nothing, and
; then no pin is ever driven, not even TX.
; Resynchronises on every falling edge, as CAN does, but without a limit on the step.
; Pins: RX = B2, TX = B1, to a 3.3 V CAN transceiver, whose TXD input has a pull-up;
; -D ROW=1 uses B6 and B5. 32 words: the last one runs on into the first.

.equ BIT   120
.equ TAIL  15
.equ SP    105
.equ WIN   64
.equ GAP   56
.equ QUIET 256
.equ ROW 0
.if ROW
.pin rx B6
.pin tx B5
.else
.pin rx B2
.pin tx B1
.endif

        SHIFT in, msb, 8, auto
        WAIT  rx, fall           ; start of frame, a 0
        SET   X, 6
pad:    IN    rx @snap           ; seven 0s: six to fill the byte, then the SOF
        JMP   X--, pad
edge:   ADDT  SP                 ; T: sample point of a 0 that starts with this edge
zero:   SET   X, 3               ; the first 0 of a run
        SET   Y, 4
z:      ADDT  BIT
        IN    rx @T+0
        JMP   HIGH rx, check     ; the first 1 of a run
        JMP   X--, z
        ADDT  BIT                ; five 0s: the next bit is a stuffed 1
more:   JMP   Y--, o             ; T: sample point of a 1
        WAIT  rx, fall, QUIET    ; five 1s: the next bit is a stuffed 0
        JMP   TO, eof            ; it did not come: end of frame
        JMP   edge
o:      ADDT  GAP
        WAIT  rx, fall, WIN      ; an edge before the next sample point?
        JMP   TO, still
        ADDT  SP                 ; yes: a 0
        IN    rx @T+0
        JMP   zero
still:  IN    rx @T+2            ; no: one more 1
check:  JMP   TXE, more
        PULL                     ; the host accepts the frame
        OUT   tx, 0 @T+TAIL      ; hold the next bit low
        ADDT  BIT
        OUT   tx, 1 @T+TAIL
        IN    rx @T+0
eof:    PUSH                     ; the bits left over
        SYNC  set, 1
