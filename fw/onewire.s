; 1-Wire bus master (DS18B20 and relatives), written after the RTL was finished. Three builds
; for the same open-drain pin, to run on two Event Machines or, swapped by the host, on one
; (docs/host-interface.md, "Changing the program"):
;   default      8 time slots per byte, LSB first. A slot is 12P: low for P, then released for
;                a 1 (or a read) or held to 11P for a 0; the line is sampled at 2P. Each byte
;                sent returns the byte sampled: send 0xFF to read.
;   -D BITS=1    one time slot per byte sent, for bit 0 of it; the byte returned is the level
;                sampled. Search ROM needs it: the host picks each bit from the last two.
;   -D RESET=1   any byte written gives one reset: low for 84P, sampled 11P after release
;                (bit 0 of the byte returned is 0 if a device answered), then high to 168P.
; Host setup: P = 6 us, 360 cycles at 60 MHz or 300 at 50 MHz. Against the DS18B20 datasheet:
; slot 72 us (60-120), write-0 low 66 us (60-120), write-1 low 6 us (1-15), sample at 12 us
; (data valid to 15), recovery 6 us (at least 1), reset low 504 us (at least 480), presence
; sample at 66 us (every device is low from 60 to 75).
; Pin: B0; -D ROW=1 uses B4. It needs the usual pull-up resistor. 18 words, 19 with RESET.

.equ RESET 0
.equ BITS 8
.equ ROW 0
.if ROW
.pin dq B4
.else
.pin dq B0
.endif

        SET   dq, 1, od
        SHIFT out, lsb, BITS
.if RESET
        SHIFT in, lsb, 1
top:    PULL  block
        ADDT  3, now
        OUT   dq, 0 @T+0
        SET   X, 83
pull:   ADDT  P
        JMP   X--, pull
        OUT   dq, 1 @T+0
        SET   X, 10
gap:    ADDT  P
        JMP   X--, gap
        IN    dq @T+0            ; presence: low from a device that is there
        SET   X, 72
rest:   ADDT  P
        JMP   X--, rest
.else
        SHIFT in, lsb, BITS
top:    PULL  block
        ADDT  3, now
slot:   OUT   dq, 0 @T+0         ; every slot starts low
        ADDT  P
        OUT   dq, OSR @T+0       ; a 1, or a read: release
        ADDT  P
        IN    dq @T+0            ; a device sending 0 is still holding the line
        SET   X, 8
hold:   ADDT  P
        JMP   X--, hold
        OUT   dq, 1 @T+0         ; the end of a 0
        ADDT  P                  ; recovery
        JMP   !OSRE, slot
.endif
        PUSH  block
        JMP   top
