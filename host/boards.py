"""How each board makes an SPI transaction for shruti_host.Shruti. MicroPython.

The chip wants SPI mode 0, most significant bit first, with SCK at most an eighth of its core
clock. It changes MISO 3 to 4 core cycles after SCK rises, so MISO has to be read before SCK rises
or as it does. The RP2040's and RP2350's SPI hardware reads it as SCK rises. machine.SoftSPI reads
it a little after, just when it changes: do not use that here.

None of this has met a real chip or FPGA yet. `bitbang` is tested against a model of the chip's
SPI port (host/tests/selftest.py); the pin numbers come from the boards' documentation."""


def bitbang(sck, mosi, cs_n, miso):
    """A transfer function from four pins: the first three are called with a level, the last one
    is called to read. Tens of kHz in MicroPython: slow, and never faster than the chip can go."""
    def xfer(data):
        got = bytearray(len(data))
        cs_n(0)
        for i, byte in enumerate(data):
            for k in range(7, -1, -1):
                mosi(byte >> k & 1)
                if miso():                                  # before the edge
                    got[i] |= 1 << k
                sck(1)
                sck(0)
        cs_n(1)
        return got
    sck(0)
    cs_n(1)
    return xfer


def pico(core_hz, sck=18, mosi=19, miso=16, cs_n=17):
    """A Raspberry Pi Pico or Pico 2 wired to an FPGA board's host port: SPI0 on its usual pins,
    at an eighth of the FPGA's core clock."""
    from machine import SPI, Pin
    spi = SPI(0, baudrate=core_hz // 8, polarity=0, phase=0, firstbit=SPI.MSB,
              sck=Pin(sck), mosi=Pin(mosi), miso=Pin(miso))
    select = Pin(cs_n, Pin.OUT, value=1)

    def xfer(data):
        got = bytearray(len(data))
        select(0)
        spi.write_readinto(bytes(data), got)
        select(1)
        return got
    return xfer


def demo_board(core_hz=60000000):
    """The Tiny Tapeout demo board: select the project, clock it, reset it, and leave the 8
    bidirectional pins to it. Uses the board's own SDK (ttboard), whose ports are slow but the
    same on every version of the board. MISO is uo_out[0]; SCK, MOSI and CS_n are ui_in[0..2]."""
    from ttboard.demoboard import DemoBoard
    tt = DemoBoard.get()
    tt.shuttle.tt_um_gautam1858_shruti.enable()
    tt.uio_oe_pico.value = 0
    tt.ui_in.value = 0b11110100                             # CS_n and M0-M3 high

    def out(i):
        def drive(level):
            tt.ui_in[i] = level
        return drive
    xfer = bitbang(out(0), out(1), out(2), lambda: int(tt.uo_out[0]))
    tt.reset_project(True)
    tt.clock_project_PWM(core_hz)
    tt.reset_project(False)
    return xfer
