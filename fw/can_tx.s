; CAN 2.0 transmitter, one frame per start, written after the RTL was finished. It waits for the
; bus to be free, sends the frame and watches every bit: it stops at once when it sends a 1 and
; reads a 0, which is a lost arbitration or, in the ACK slot, the acknowledge.
; Host setup: P is not used. The timing is set at assembly, in core cycles, as for can_rx.s;
;   HOLD + QUIET = 10.5 bit times (one of them a power of two), JOIN = a power of two of about
;   half a bit time. The bus is free after 11 bits of 1; another node that starts in the last
;   half bit is joined, so that the identifiers decide who goes on.
; Host interface: write the frame's bits, stuffed, CRC and all, MSB first and filled up with 1s
; (fw.host.can_bits, can_tx_bytes), and keep the TX FIFO from running empty: that ends the
; frame. Every bit read back comes in the RX FIFO, the last byte filled up with 0s.
; The program then halts, which raises IRQ. fw.host.can_result compares sent and read back: it
; finds the acknowledge, or the bit where the arbitration was lost. Start it again to retry.
; It does not resynchronise while it sends, so clocks may differ by 0.5% as CAN allows; the
; sample point then moves by less than a tenth of a bit until the arbitration is over.
; Pins: RX = B2, TX = B1, to a 3.3 V CAN transceiver; -D ROW=1 uses B6 and B5. 23 words.

.equ BIT   120
.equ TAIL  15
.equ SP    105
.equ HOLD  236
.equ QUIET 1024
.equ JOIN  64
.equ ROW 0
.if ROW
.pin rx B6
.pin tx B5
.else
.pin rx B2
.pin tx B1
.endif

        SET   tx, 1
        SHIFT out, msb, 8
        SHIFT in, msb, 8, auto
        PULL  block
idle:   WAIT  rx, high           ; T: the bus went to 1, or is there already
        ADDT  HOLD
        WAIT  rx, fall, QUIET    ; still 1 after 10.5 bits?
        JMP   TO, free
        JMP   idle
free:   WAIT  rx, fall, JOIN     ; another node starts now, or nobody does
        JMP   TO, bit            ; (clears TO)
bit:    OUT   tx, OSR @T+3       ; T: 3 cycles before the bit starts
        ADDT  SP
        IN    rx @T+3            ; sample
        ADDT  TAIL
        JMP   LOW rx, zero
next:   JMP   !OSRE, bit
        JMP   TXE, stop          ; nothing more: the frame is over
        PULL
        JMP   bit
zero:   JMP   LOW tx, next       ; read 0: did this node send it?
stop:   PUSH  block
        HALT
