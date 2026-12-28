; PS/2 device (a keyboard or mouse) sending to a host: the device makes the clock, 11 bits per
; frame, each valid while the clock is low. Written after the RTL was finished.
; Host setup: P = half the clock period. P = 2400 at 60 MHz gives 40 us low and 40 us high
; (12.5 kHz; the bus allows 30-50 us each, 10-16.7 kHz).
; Host interface: 11-bit words, low byte first, sent LSB first: start 0, 8 data bits, odd
; parity, stop 1 (fw.host.ps2_frame).
; The PC may hold the clock low to stop the device. The program waits for the clock to be
; high before a frame and looks at it again just before it pulls it low for each bit. If the
; PC has taken it, the program releases data, drops the frame and sets SYNC flag 1: the host
; sends the frame again. After a whole frame it sets flag 0, so a PC that takes the clock as
; soon as it has its byte, as most do, does not get it twice. Queue one frame at a time.
; Receiving commands from the PC needs its own program.
; Pins: CLK = B2, DATA = B3, both open-drain; -D ROW=1 uses B6, B7. 22 words.

.equ ROW 0
.if ROW
.pin clk  B6
.pin data B7
.else
.pin clk  B2
.pin data B3
.endif

        SET   clk, 1, od
        SET   data, 1, od
        SHIFT out, lsb, 11
top:    PULL  block
        WAIT  clk, high          ; the PC is not holding the clock
        ADDT  P
bit:    OUT   data, OSR @T+8     ; data changes in the middle of the high phase
        ADDT  P/2
        IN    clk @T+0
        JMP   LOW clk, held      ; the PC took the clock
        OUT   clk, 0 @T+6
        ADDT  P
        OUT   clk, 1 @T+6
        ADDT  P/2
        JMP   !OSRE, bit
        IN    clk @T+0           ; let the last clock finish
        SYNC  set, 0             ; sent
        JMP   top
held:   SET   data, 1, od        ; give up this frame
        SYNC  set, 1
        SHIFT out, lsb, 11       ; forget the rest of the word
        JMP   top
