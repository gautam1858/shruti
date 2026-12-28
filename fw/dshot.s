; DShot motor commands (drone ESCs): 16-bit frames, each bit a high pulse of 3/8 (0) or 3/4 (1)
; of the bit time. Written after the RTL was finished: no hardware knows this protocol.
; Host setup: P = the bit time in cycles. The program builds the bit from P/4 and P/8 steps,
; which round down, so P = 100 gives a 99-cycle bit at 60 MHz (606 kbit/s for DShot600,
; pulses of 0.62 and 1.23 us) and P = 84 an 83-cycle bit at 50 MHz (602 kbit/s).
; DShot300 and DShot150 are the same with P doubled or doubled twice.
; Host interface: one 16-bit word per frame, low byte first, sent MSB first: throttle (11
; bits), telemetry request, checksum (fw.host.dshot_frame). The line rests low for at least
; 2 bit times after each frame. Pin: B1 by default; -D ROW=1 uses B5. 16 words.

.equ ROW 0
.if ROW
.pin dout B5
.else
.pin dout B1
.endif

        SET   dout, 0
        SHIFT out, msb, 16
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3): the last gap is always kept
bit:    OUT   dout, 1 @T+0       ; every bit starts high
        ADDT  P/4
        ADDT  P/8
        OUT   dout, OSR @T+0     ; a 0 ends after 3/8
        ADDT  P/4
        ADDT  P/8
        OUT   dout, 0 @T+0       ; a 1 ends after 3/4
        ADDT  P/4
        JMP   !OSRE, bit
        ADDT  P/2
        ADDT  P                  ; the gap after the frame
        ADDT  P/2
        JMP   top
