; Low-speed USB receiver, 1.5 Mbit/s at 60 MHz, written after the RTL was finished. It finds each
; bit from the edges, undoes NRZI, takes the stuffed bits out and finds the end of the packet.
; Host setup: none, P is not used. A bit is 40 cycles.
; Host interface: the bytes of a packet from SYNC (0x80) on, LSB first as USB counts them: SYNC,
; PID, then what the PID calls for. SYNC flag 1 is set at the end of a packet, one bit into its
; SE0, or when six 1s are not followed by a stuffed 0. Checking CRC5 and CRC16 is the host's
; (fw.host.usb_packet). A packet comes at 187,500 bytes a second, so the host must read the
; 4-byte FIFO at least every 21 us; if it does not, the LATE flag is set. The end of packet that
; a PC sends every millisecond to keep the bus awake gives flag 1 alone.
; How it works: a 0 is an edge and a 1 is a bit time without one, so WAIT with a timeout tells
; them apart, and every edge sets the time for the bits after it. No instruction shifts in a
; constant, so two spare pins hold a 0 and a 1 to read them from.
; With usb_ls_tx.s in the other Event Machine the chip is a device. The transmitter puts its data
; on the same pin ONE, and the first bit of a packet is a 0, so a low ONE means that the packet
; is the chip's own: it is left out, up to SYNC flag 2.
; Pins: D+ = B0, D- = B1, only read; ONE = B5 and ZERO = B6 are driven and stay unconnected.
; 23 words.

.pin dp   B0
.pin dm   B1
.pin one  B5
.pin zero B6

        SET   zero, 0
top:    SET   one, 1
idle:   SHIFT in, lsb, 8, auto   ; drops the bit that the SE0 may have left
        WAIT  dm, fall           ; J to K: the first 0 of SYNC
        JMP   LOW one, own
edge:   IN    zero @snap
stuff:  ADDT  20                 ; T: the middle of the bit that began with the edge
        SET   X, 5
bit:    ADDT  8
        WAIT  dm, any, 32        ; an edge before the middle of the next bit?
        JMP   TO, same
        JMP   edge
same:   JMP   HIGH dp, hold      ; no: a 1, or both lines low
        JMP   LOW dm, eop
hold:   IN    one @snap
        JMP   X--, bit
        WAIT  dm, any, 64        ; six 1s: the next edge is a stuffed 0
        JMP   TO, eop            ; none: this is no packet but an idle bus
        JMP   stuff
eop:    SYNC  set, 1             ; SE0: the end of the packet
        JMP   idle
own:    SYNC  wait, 2            ; the transmitter has let go of the bus
        JMP   top
