; RC-5 infrared remote control frames, as Manchester code on one pin: the first half of a bit is
; its complement, the second half the bit, so a 1 is a rise in the middle of the bit. This is the
; worked example of docs/new-protocol.md. Written after the RTL was finished.
; Host setup: P = half a bit, 53,333 for 889 us at 60 MHz.
; Host interface: one 14-bit word per frame, low byte first, sent MSB first; its first bit is
; always 1 (fw.host.rc5_frame). The line rests low. The output is the envelope: an infrared LED
; also needs the 36 kHz carrier. Pin: B1; -D ROW=1 uses B5. 12 words.

.equ ROW 0
.if ROW
.pin tx B5
.else
.pin tx B1
.endif

        SET   tx, 0
        SHIFT out, msb, 14
top:    PULL  block
        ADDT  3, now             ; T := max(T, now + 3): never before the last frame has ended
bit:    OUT   tx, ~OSR @T+0      ; first half: the complement (the bit stays in the OSR)
        ADDT  P
        OUT   tx, OSR @T+0       ; second half: the bit
        ADDT  P
        JMP   !OSRE, bit
        OUT   tx, 0 @T+0         ; rest low, for half a bit at least
        ADDT  P
        JMP   top
