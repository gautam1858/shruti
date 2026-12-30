; Low-speed USB transmitter, 1.5 Mbit/s at 60 MHz, written after the RTL was finished: NRZI, bit
; stuffing and the end of the packet are done here.
; Host setup: none, P is not used. A bit is 40 cycles.
; Host interface: the bytes of a packet from SYNC (0x80) on, CRC included, LSB first
; (fw.host.usb_send). The first byte starts it: the first edge comes 27 cycles
; after the byte arrives. An empty TX FIFO at the end of a byte ends the packet, so the host
; writes one byte every 5.3 us or sooner. Both lines are released after the packet, and SYNC
; flag 2 is set for usb_ls_rx.s.
; How it works: the ISA cannot branch on a data bit, so each bit goes to a spare pin first and
; the program branches on that. X counts the 1s for the stuffing.
; Pins: D+ = B0, D- = B1, through 22 to 33 ohm; DATA = B5 stays unconnected. A device needs
; 1.5 kohm from D- to 3.3 V. 32 words.

.pin dp   B0
.pin dm   B1
.pin data B5

        SHIFT out, lsb, 8
top:    PULL  block
        SET   dm, 1              ; J
        SET   dp, 0
        ADDT  4, now
bit:    OUT   data, OSR @T+2     ; T: half a bit before the bit starts
        IN    data @T+6          ; (waits until it can be read)
        JMP   HIGH data, one
flip:   SET   X, 5               ; a 0: change the level
        JMP   HIGH dp, toj
        OUT   dp, 1 @T+20
        OUT   dm, 0 @T+20
        JMP   next
toj:    OUT   dp, 0 @T+20
        OUT   dm, 1 @T+20
next:   ADDT  40
        JMP   !OSRE, bit
        JMP   TXE, eop
        PULL
        JMP   bit
one:    JMP   X--, next          ; a 1: leave it
        ADDT  40                 ; the sixth: a 0 follows it
        JMP   flip
eop:    OUT   dp, 0 @T+20        ; both low for two bits, J for one, then let go
        OUT   dm, 0 @T+20
        ADDT  100
        OUT   dm, 1 @T+0
        IN    dm @T+40
        SET   dp, 1, od
        SET   dm, 1, od
        SYNC  set, 2
        JMP   top
