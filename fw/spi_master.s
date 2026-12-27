; SPI master, modes 0-3, MSB first: one byte per chip select, or bursts (BURST = 1).
; The mode is set at assembly: CPOL and CPHA below, overridden with -D CPOL=1 -D CPHA=1
; (python -m asm) or fw.load("spi_master", CPOL=1, CPHA=1). Mode 0 is the default.
; Host setup: P = half the SCK period in cycles.
; Pins: Tiny Tapeout's recommended Pmod pinout for SPI on the uio header, top
; row by default (CS, MOSI, MISO, SCK = uio[0..3]); -D ROW=1 moves it to the bottom row (uio[4..7]).
; Host interface: each byte written to the TX FIFO is sent on MOSI; the byte
; clocked in on MISO at the same time is pushed to the RX FIFO.
; Timing: SCK idles at CPOL. CS falls; the first leading edge (SCK leaving its
; idle level) comes P later, and each SCK level lasts exactly P. With CPHA = 0,
; MOSI bit 7 goes out with CS, later bits on trailing edges, and both ends sample
; on leading edges. With CPHA = 1, MOSI changes on leading edges and both ends
; sample on trailing edges. CS rises P after the last trailing edge and stays
; high for at least P.
; Bursts: -D BURST=1 keeps CS low across as many bytes as the host wants, for devices
; that take a command, an address and data in one select (flash, most sensors). The host
; then writes two bytes to the TX FIFO per byte sent, low byte first, holding a 9-bit word:
; the data byte in bits 8..1 and, in bit 0, the level CS takes afterwards (0 = stay
; selected, 1 = deselect). SCK pauses at its idle level, with CS low, while the FIFO is
; empty, so a slow host stretches a transfer but cannot break it. 20 words.

.equ BURST 0
.equ CPOL 0
.equ CPHA 0
.if CPOL
.define IDLE   1
.define ACTIVE 0
.else
.define IDLE   0
.define ACTIVE 1
.endif

.equ ROW 0
.if ROW
.pin cs   B4
.pin mosi B5
.pin miso B6
.pin sck  B7
.else
.pin cs   B0
.pin mosi B1
.pin miso B2
.pin sck  B3
.endif

        SET   cs, 1
        SET   sck, IDLE
.if BURST
        SHIFT out, msb, 9        ; 8 data bits, then the CS level that follows them
.else
        SHIFT out, msb, 8
.endif
        SHIFT in, msb, 8
top:    PULL  block
.if BURST
        SET   X, 7               ; the OSR still holds the CS bit after 8 data bits
.endif
        ADDT  3, now             ; T := max(T, now + 3): two OUTs at T below, both on time
        OUT   cs, 0 @T+0         ; select
.if !CPHA
bit:    OUT   mosi, OSR @T+0     ; data out before the leading edge
        ADDT  P
        OUT   sck, ACTIVE @T+0   ; leading edge
        IN    miso @T+0          ; sample MISO at the leading edge
        ADDT  P
        OUT   sck, IDLE @T+0     ; trailing edge
.else
bit:    ADDT  P
        OUT   sck, ACTIVE @T+0   ; leading edge
        OUT   mosi, OSR @T+0     ; data out on the leading edge
        ADDT  P
        OUT   sck, IDLE @T+0     ; trailing edge
        IN    miso @T+0          ; sample MISO at the trailing edge
.endif
.if BURST
        JMP   X--, bit
        ADDT  P
        OUT   cs, OSR @T+0       ; deselect, or stay selected for the next byte
.else
        JMP   !OSRE, bit
        ADDT  P
        OUT   cs, 1 @T+0         ; deselect
.endif
        PUSH  block              ; received byte to the RX FIFO
        ADDT  P                  ; CS stays high (or SCK idle) for at least P
        JMP   top
