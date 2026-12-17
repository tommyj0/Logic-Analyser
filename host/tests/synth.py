#!/usr/bin/env python3
"""Synthetic SPI, I2C and UART captures for testing decode.py.

Each generator builds ideal waveforms in continuous time, which are then
sampled at the capture rate and written with la.py's own VCD/CSV writers, so
the files look exactly like real captures.

Run it to write example captures you can feed to decode.py:
    ./host/tests/synth.py [OUTDIR]          (default: build/captures)
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import la  # noqa: E402


class Wave:
    """Levels of a few channels as (time, level) events."""

    def __init__(self, idle):
        self.idle = dict(idle)                 # channel -> initial level
        self.events = {ch: [] for ch in idle}
        self.t = 0.0                           # generator's cursor

    def set(self, ch, level, t=None):
        self.events[ch].append((self.t if t is None else t, level))

    def wait(self, dt):
        self.t += dt

    def sample(self, rate, tail=0.0):
        """Sample every channel at `rate` until the cursor plus `tail`."""
        n = int((self.t + tail) * rate) + 1
        words = [0] * n
        for ch, evs in self.events.items():
            evs = sorted(evs, key=lambda e: e[0])
            level, j = self.idle[ch], 0
            for k in range(n):
                t = k / rate
                while j < len(evs) and evs[j][0] <= t:
                    level = evs[j][1]
                    j += 1
                if level:
                    words[k] |= 1 << ch
        return words


def spi(mosi, miso=None, freq=1e6, mode=0, bits=8, lsb_first=False,
        sck=0, mosi_ch=1, miso_ch=2, cs_ch=3, use_cs=True, word_gap=0.0,
        frame_gap=4e-6, lead=2e-6):
    """One CS frame per entry of `mosi` (a list of word lists)."""
    cpol, cpha = mode >> 1, mode & 1
    h = 0.5 / freq
    w = Wave({sck: cpol, mosi_ch: 0, miso_ch: 0, cs_ch: 1})
    w.wait(lead)
    for f, frame in enumerate(mosi):
        back = miso[f] if miso else [0] * len(frame)
        if use_cs:
            w.set(cs_ch, 0)
        w.wait(h)
        for word, rword in zip(frame, back):
            order = range(bits) if lsb_first else reversed(range(bits))
            for i in order:
                if cpha == 0:
                    w.set(mosi_ch, (word >> i) & 1)
                    w.set(miso_ch, (rword >> i) & 1)
                    w.wait(h)
                    w.set(sck, 1 - cpol)
                    w.wait(h)
                    w.set(sck, cpol)
                else:
                    w.wait(h)
                    w.set(sck, 1 - cpol)
                    w.set(mosi_ch, (word >> i) & 1, w.t + h / 4)
                    w.set(miso_ch, (rword >> i) & 1, w.t + h / 4)
                    w.wait(h)
                    w.set(sck, cpol)
            w.wait(word_gap)
        w.wait(h)
        if use_cs:
            w.set(cs_ch, 1)
        w.wait(frame_gap)
    return w


def i2c(transactions, freq=100e3, scl=0, sda=1, stretch=0.0, lead=5e-6):
    """transactions: list of lists of (address, read, data, nack_last).

    Each inner tuple is one segment (START or repeated START).  For a write
    the target ACKs every byte; for a read the controller ACKs every byte
    but the last when nack_last is set.  An address of None makes the
    target NACK its address.
    """
    h = 0.5 / freq
    w = Wave({scl: 1, sda: 1})
    w.wait(lead)

    def bit(v, extra=0.0):
        w.wait(h / 2)
        w.set(sda, v)
        w.wait(h / 2 + extra)
        w.set(scl, 1)
        w.wait(h)
        w.set(scl, 0)

    def byte(v, ack, extra=0.0):
        for i in reversed(range(8)):
            bit((v >> i) & 1)
        bit(0 if ack else 1, extra)

    for tr in transactions:
        for n, (addr, read, data, nack_last) in enumerate(tr):
            if n:                       # repeated START: release SDA, raise SCL
                w.wait(h / 2)
                w.set(sda, 1)
                w.wait(h / 2)
                w.set(scl, 1)
                w.wait(h / 2)
            w.set(sda, 0)               # START
            w.wait(h / 2)
            w.set(scl, 0)
            a = 0x7F if addr is None else addr
            byte(a << 1 | int(read), addr is not None, stretch)
            if addr is None:
                break
            for k, d in enumerate(data):
                last = k == len(data) - 1
                byte(d, not (read and nack_last and last))
        w.wait(h / 2)                   # STOP
        w.set(sda, 0)
        w.wait(h / 2)
        w.set(scl, 1)
        w.wait(h / 2)
        w.set(sda, 1)
        w.wait(10 * h)
    return w


def uart(messages, baud=115200, ch=0, bits=8, parity="none", stop=1,
         invert=False, gap_bits=30, wave=None, lead_bits=5, bad_parity=()):
    """messages: list of byte strings, separated by gap_bits of idle."""
    T = 1 / baud
    idle = 0 if invert else 1
    w = wave or Wave({ch: idle})
    if wave is not None:
        w.idle.setdefault(ch, idle)
        w.events.setdefault(ch, [])
    t = w.t + lead_bits * T
    count = 0

    def put(level):
        nonlocal t
        w.set(ch, level ^ invert, t)
        t += T

    for msg in messages:
        for b in msg:
            put(0)
            for i in range(bits):
                put((b >> i) & 1)
            if parity != "none":
                p = bin(b).count("1") % 2
                if parity == "odd":
                    p ^= 1
                if count in bad_parity:
                    p ^= 1
                put(p)
            w.set(ch, 1 ^ invert, t)
            t += stop * T
            count += 1
        t += gap_bits * T
    w.t = max(w.t, t)
    return w


def write(path, words, rate, channels=8):
    if path.endswith(".csv"):
        la.write_csv(path, words, rate, channels)
    else:
        la.write_vcd(path, words, rate, channels)


EXAMPLES = {
    # file name: decode.py arguments
    "spi_mode0.vcd": "spi --sck 0 --mosi 1 --miso 2 --cs 3",
    "i2c_100k.vcd": "i2c --scl 0 --sda 1",
    "uart_115200.vcd": "uart --rx 0 --tx 1",
}


def examples(outdir):
    os.makedirs(outdir, exist_ok=True)
    w = spi([[0x9F, 0, 0, 0], [0x03, 0x00, 0x10, 0x00, 0, 0]],
            [[0xFF, 0xEF, 0x40, 0x18], [0xFF] * 4 + [0xCA, 0xFE]], freq=1e6)
    write(os.path.join(outdir, "spi_mode0.vcd"), w.sample(10e6), 10e6)

    w = i2c([[(0x50, False, [0x00, 0x10], False), (0x50, True, [0xAB, 0xCD], True)],
             [(0x3C, False, [0x80, 0xAF], False)]], freq=100e3)
    write(os.path.join(outdir, "i2c_100k.vcd"), w.sample(10e6), 10e6)

    w = uart([b"Hello, world!\r\n", b"AT+GMR\r\n"], baud=115200, ch=0)
    w.t = 0
    w = uart([b"OK\r\n"], baud=115200, ch=1, wave=w, lead_bits=400)
    write(os.path.join(outdir, "uart_115200.vcd"), w.sample(10e6, tail=1e-4), 10e6)

    for name, args in EXAMPLES.items():
        print(f"./host/decode.py {args.split()[0]} {os.path.join(outdir, name)} "
              f"{' '.join(args.split()[1:])}")


if __name__ == "__main__":
    examples(sys.argv[1] if len(sys.argv) > 1 else "build/captures")
