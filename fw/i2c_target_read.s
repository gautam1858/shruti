; I2C target, the read half: sends bytes to a master while fw/i2c_target.s, unchanged, runs on
; the other engine with the same two pins. That program sees every byte on the bus, address
; bytes and the ones sent here alike, and has no room left for sending.
; Host setup: run this on engine 1 and i2c_target on engine 0. To answer a read address:
;   1. write the first byte to this engine's TX FIFO;
;   2. write the answer 0x00 (ACK) to engine 0, which is holding SCL low until it comes.
; For each byte sent, engine 0 returns that byte as seen on the bus and needs the answer 0xFF,
; which leaves the ACK clock to the master (these can be queued ahead), and this engine returns
; the master's answer: 0 (ACK, it wants another byte) or 1 (NACK, the last). After an ACK the
; program holds SCL low until the next byte is in the FIFO. Queue one byte at a time: after a
; NACK the FIFO must be empty, or its byte would go out in the next transaction.
; The engines never drive a line at the same time: engine 0 takes SDA for the ACK clock of
; bytes from the master and SCL just before each ACK clock; this one takes SDA for the data
; bits and SCL just after the ACK clock.
; Pins as i2c_target: SCL = B2, SDA = B3; -D ROW=1 uses B6, B7. 23 words.

.equ ROW 0
.if ROW
.pin scl B6
.pin sda B7
.else
.pin scl B2
.pin sda B3
.endif

        SET   sda, 1, od
        SET   scl, 1, od
        SHIFT out, msb, 8
        SHIFT in, msb, 1
top:    PULL  block              ; the first byte: SCL is held low before the address's ACK
        WAIT  scl, rise
        WAIT  scl, fall          ; end of that ACK clock
bit:    OUT   sda, OSR @T+9      ; after engine 0 has let go of SDA (T+8)
clk:    WAIT  scl, rise
        WAIT  scl, fall
        JMP   !OSRE, bit
        OUT   sda, 1 @T+9        ; the ninth clock is the master's
        WAIT  scl, rise
        IN    sda @snap
        PUSH  block
        JMP   HIGH sda, top      ; NACK: done
        WAIT  scl, fall
        OUT   scl, 0 @T+2        ; hold SCL until the next byte is here
        PULL  block
        ADDT  2, now
        OUT   sda, OSR @T+4      ; after engine 0's release here too
        OUT   scl, 1 @T+20       ; after the data setup time
        JMP   clk
