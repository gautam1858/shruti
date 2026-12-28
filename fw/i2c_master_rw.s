; I2C master for any transaction: writes, reads, repeated STARTs, any number of bytes.
; i2c_master.s frames a write by itself but fills all 32 words. This program instead runs
; one bus step at a time and takes the steps from the host, 2 bits each:
;   first bit   0: a clock. SCL falls, SDA changes, SCL is released and seen high.
;               1: no clock. SCL stays high while SDA changes: a START or a STOP.
;   second bit  the level SDA takes (1 = released, so the target can drive it).
; So a data bit b is "0 b", a START is "1 0", a STOP is "0 0" then "1 1", a repeated START
; is "0 1" then "1 0", and an ACK or a read bit is "0 1" with the target driving SDA.
; fw/host.py builds the steps for a list of writes and reads and decodes the answer.
; What the chip does itself: every edge's timing, clock stretching, and sampling SDA in the
; middle of each SCL high phase. If the host is late the bus waits with SCL high, which I2C
; allows for any time.
; Host interface: 8 steps per 16-bit word, first step in the top bits, low byte first. Each
; word returns a 16-bit word: 2 bits per step, the second being the SDA sample.
; Host setup: P = the SCL low time. Speed grade at assembly as in i2c_master.s: FAST = 0
; holds SCL high for P, FAST = 1 for P/2. At 60 MHz: P = 300 for 99.7 kHz, or FAST = 1 and
; P = 100 for 395 kHz.
; Pins: Tiny Tapeout's Pmod pinout for I2C (SCL = uio[2], SDA = uio[3]); -D ROW=1 moves it
; to the bottom row (uio[6], uio[7]). Both lines are open-drain. 19 words.

.equ FAST 0
.if FAST
.define HALF P/4
.else
.define HALF P/2
.endif

.equ ROW 0
.if ROW
.pin scl B6
.pin sda B7
.else
.pin scl B2
.pin sda B3
.endif

        SET   scl, 1, od         ; release both lines (open-drain)
        SET   sda, 1, od
        SHIFT out, msb, 16
        SHIFT in, msb, 16
top:    PULL  block              ; 8 steps
        ADDT  3, now             ; T := max(T, now + 3): on time after any wait
step:   OUT   scl, OSR @T+0      ; 0: SCL falls. 1: SCL stays high
        OUT   sda, OSR @T+8      ; SDA changes 8 cycles later
        IN    scl @T+10          ; wait until this step's SCL level is visible
        ADDT  P
        JMP   HIGH scl, up       ; no clock in this step
        OUT   scl, 1 @T+0        ; release SCL
        WAIT  scl, rise          ; clock stretching: T := SCL seen rising
up:     ADDT  HALF
        IN    sda @T+0           ; sample in the middle of the high phase
        ADDT  HALF
        JMP   !OSRE, step
        PUSH  block
        JMP   top
