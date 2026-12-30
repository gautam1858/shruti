; Manchester receiver: RC-5 infrared remotes, EM4100 card readers, DALI, or any line where each
; bit has an edge in its middle. Written after the RTL was finished.
; Host setup: P = half a bit; 2^QUIET = a power of two from P to 2P (fw.host.manchester_build).
; Every edge in the middle of a bit sets T again, so the sender's clock may be off by a fifth.
; The first edge must be such a middle: a rise, or with -D FALL=1 a fall. Started in the middle of
; traffic, or on a sender that never pauses, the program finds the middles by itself at the
; first two bits that differ.
; Host interface: the level of the first half of every bit after the first, MSB first, in bytes;
; that is the bit or its complement, by the protocol's polarity (fw.host.manchester_bits). After
; the last bit comes one sample of the resting line, then, when no more edges come, the bits left
; over in a byte of their own (0 to 7 of them, from the top) and SYNC flag 1.
; Pin: B2; -D ROW=1 uses B6. 11 words.

.equ QUIET 16
.equ FALL 0
.equ ROW 0
.if ROW
.pin rx B6
.else
.pin rx B2
.endif

start:  SHIFT in, msb, 8, auto
.if FALL
        WAIT  rx, fall
.else
        WAIT  rx, rise
.endif
bit:    ADDT  P                  ; T was the middle of a bit
        ADDT  P/2                ; T: a quarter into the next one
        IN    rx @T+0
        WAIT  rx, any, 2^QUIET   ; its middle: T is that edge
        JMP   TO, over
        JMP   bit
over:   PUSH
        SYNC  set, 1
        JMP   start
