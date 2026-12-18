#!/usr/bin/env python3
"""Host tool for the Basys 3 debug machine: a logic analyser (SUMP protocol
over the USB-UART) and a USB-to-serial bridge on a Pmod header.

Examples:
    ./host/la.py info
    ./host/la.py capture --rate 100M --samples 8192 -o capture.vcd
    ./host/la.py capture --rate 10M --samples 65536 --pre 25 --trigger 0=r,3=1 -o spi.vcd
    ./host/la.py selftest
    ./host/la.py serial -b 115200                  # terminal on JC pin 2 (TX) / pin 3 (RX)
    ./host/la.py serial --header jxadc --tx 1 --rx 7 -b 9600 --parity E
    ./host/la.py serial --detach                   # release the header pins
    ./host/la.py serial -b auto                    # measure the target's baud first
    ./host/la.py baud --header jc --rx 3           # just measure it

Captures use channels 0-7 by default.  With 8 channels the FPGA packs two
samples per RAM word, so up to 131072 samples fit; --channels 16 records all
16 channels with up to 65536 samples.  (Those are the default build's
figures; the CHANNELS and ADDR_W parameters in rtl/top.sv change them.)

Trigger terms are CHANNEL=COND, comma separated, where COND is 0, 1,
r (rising) or f (falling).  All terms must hold; edge terms fire when at
least one of them has just changed into its level.

The serial bridge shares the USB-UART with the analyser.  `serial` attaches
the target port and switches the link to a transparent pipe; Ctrl-] in the
terminal sends a UART break, which returns the board to SUMP mode.  The port
stays attached (and buffers what the target sends) while you capture.  Every
command here starts with a break, so it works whichever mode the board is in.
"""

import argparse
import struct
import sys
import time

CLK_HZ = 100_000_000
DEFAULT_PORT = "/dev/ttyUSB1"     # Basys 3: ttyUSB0 is JTAG, ttyUSB1 is the UART
DEFAULT_BAUD = 4_000_000

# opcodes (see rtl/headers/sump.vh)
RESET, RUN, ID, METADATA = 0x00, 0x01, 0x02, 0x04
DIVIDER, READ_DELAY, FLAGS = 0x80, 0x81, 0x82
READ_COUNT, DELAY_COUNT = 0x83, 0x84
TRIG_MASK, TRIG_VALUE, TRIG_CONFIG, TRIG_EDGE = 0xC0, 0xC1, 0xC2, 0xC3
SERIAL_CFG, SERIAL_ENTER = 0xB0, 0xB1
BAUD_MEASURE, BAUD_READ = 0xB2, 0xB3
FLAG_INT_TEST = 1 << 11
TRIG_START = 1 << 27


def long_cmd(op, value):
    return bytes([op]) + struct.pack("<I", value & 0xFFFFFFFF)


def parse_rate(text):
    mult = {"k": 1e3, "M": 1e6}
    if text and text[-1] in mult:
        return float(text[:-1]) * mult[text[-1]]
    return float(text)


def parse_trigger(text, channels):
    mask = value = edge = 0
    if not text:
        return mask, value, edge
    for term in text.split(","):
        ch, _, cond = term.partition("=")
        ch = int(ch)
        if not 0 <= ch < channels:
            raise ValueError(f"channel {ch} out of range")
        bit = 1 << ch
        cond = cond.strip().lower()
        if cond not in ("0", "1", "r", "f"):
            raise ValueError(f"bad trigger condition '{cond}' (use 0, 1, r or f)")
        mask |= bit
        if cond in ("1", "r"):
            value |= bit
        if cond in ("r", "f"):
            edge |= bit
    return mask, value, edge


HEADERS = {"ja": 0, "jb": 1, "jc": 2, "jxadc": 3}
PARITY = {"N": 0, "E": 1, "O": 2}
SERIAL_FIFO = 2048          # bytes buffered host -> target in the FPGA


def pmod_pin_index(pin):
    """Pmod pin number (1-4, 7-10) -> index 0-7 within the header."""
    if 1 <= pin <= 4:
        return pin - 1
    if 7 <= pin <= 10:
        return pin - 3
    raise ValueError(f"Pmod pin {pin} is not a signal pin (use 1-4 or 7-10)")


def serial_cfg_word(baud, header="jc", tx=2, rx=3, parity="N", stopbits=1, enable=True):
    """Data word for SERIAL_CFG (field layout in rtl/headers/sump.vh)."""
    cpb = round(CLK_HZ / baud)
    if not 8 <= cpb < 1 << 20:
        raise ValueError(f"baud {baud} out of range ({CLK_HZ // (1 << 20) + 1}"
                         f" to {CLK_HZ // 8})")
    if header.lower() not in HEADERS:
        raise ValueError(f"unknown header '{header}' (use {', '.join(HEADERS)})")
    if parity.upper() not in PARITY:
        raise ValueError("parity must be N, E or O")
    if stopbits not in (1, 2):
        raise ValueError("stop bits must be 1 or 2")
    return (cpb | HEADERS[header.lower()] << 20 | pmod_pin_index(tx) << 22
            | pmod_pin_index(rx) << 25 | PARITY[parity.upper()] << 28
            | (stopbits == 2) << 30 | int(enable) << 31)


STANDARD_BAUDS = (300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 31250,
                  38400, 57600, 74880, 115200, 128000, 230400, 250000, 256000,
                  460800, 500000, 576000, 921600, 1000000, 1500000, 2000000,
                  3000000, 4000000)


def snap_baud(raw, tolerance=0.04):
    """Nearest standard rate if within tolerance, else the raw rate rounded."""
    best = min(STANDARD_BAUDS, key=lambda b: abs(b / raw - 1))
    return best if abs(best / raw - 1) <= tolerance else round(raw)


def parse_metadata(data):
    """Return a dict from a metadata byte string (stops at key 0x00)."""
    meta, i = {}, 0
    while i < len(data):
        key = data[i]
        i += 1
        if key == 0x00:
            break
        kind = key >> 5
        if kind == 0:                       # null-terminated string
            end = data.index(0, i)
            meta[key] = data[i:end].decode(errors="replace")
            i = end + 1
        elif kind == 1:                     # 32-bit, MSB first
            meta[key] = struct.unpack(">I", data[i:i + 4])[0]
            i += 4
        elif kind == 2:                     # 8-bit
            meta[key] = data[i]
            i += 1
        else:
            raise ValueError(f"unknown metadata key 0x{key:02x}")
    return meta


class Cancelled(Exception):
    """Raised by Analyser.read_exact when Analyser.cancel is set."""


class Analyser:
    def __init__(self, port):
        self.port = port
        self.channels = 16
        self.mem_bytes = 2 * 65536
        self.max_rate = CLK_HZ
        self.cancel = None          # optional threading.Event that aborts a wait

    def read_exact(self, n, timeout=None):
        """Read n bytes; timeout None waits forever (e.g. for a trigger)."""
        buf = bytearray()
        start = time.monotonic()
        while len(buf) < n:
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled()
            chunk = self.port.read(n - len(buf))
            if chunk:
                buf += chunk
                start = time.monotonic()   # timeout is for inactivity
            elif timeout is not None and time.monotonic() - start > timeout:
                break
        return bytes(buf)

    def resync(self):
        """UART break: back to SUMP mode, drop any half-sent command."""
        self.port.flush()
        self.port.send_break(0.01)      # the FPGA needs at least 1 ms
        time.sleep(0.01)
        self.port.reset_input_buffer()

    def serial_attach(self, word, enter=True):
        self.port.write(long_cmd(SERIAL_CFG, word))
        if enter:
            self.port.write(long_cmd(SERIAL_ENTER, 0))
        self.port.flush()

    def baud_start(self, header, rx):
        """Start (or restart) auto-baud on a header pin; the pin is only read."""
        if header.lower() not in HEADERS:
            raise ValueError(f"unknown header '{header}' (use {', '.join(HEADERS)})")
        word = HEADERS[header.lower()] << 20 | pmod_pin_index(rx) << 25
        self.port.write(long_cmd(BAUD_MEASURE, word))
        self.port.flush()

    def baud_read(self):
        """(shortest edge gap in clocks or None, edges seen) since baud_start."""
        self.port.write(long_cmd(BAUD_READ, 0))
        self.port.flush()
        data = self.read_exact(4, timeout=1.0)
        if len(data) != 4:
            raise IOError("no auto-baud reply (is the bitstream older than auto-baud?)")
        word = struct.unpack("<I", data)[0]
        clocks = word & 0xFFFFF
        return (None if clocks == 0xFFFFF else clocks), word >> 20

    def measure_baud(self, header, rx, seconds=2.0, enough_edges=200):
        """Watch a pin for up to `seconds` (less once enough edges were seen).

        Returns a dict with clocks, edges, raw and baud (snapped to a standard
        rate), or None if the line had fewer than two edges.  The shortest gap
        is one bit only if the traffic has a lone 0 or 1 bit, so the result
        can be a multiple of the true rate's bit time on odd traffic: send
        some 'U' (0x55) if in doubt.
        """
        self.baud_start(header, rx)
        end = time.monotonic() + seconds
        clocks, edges = None, 0
        while True:
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled()
            clocks, edges = self.baud_read()
            if time.monotonic() >= end or edges >= enough_edges:
                break
        if clocks is None:
            return None
        raw = CLK_HZ / clocks
        return {"clocks": clocks, "edges": edges, "raw": raw, "baud": snap_baud(raw)}

    def reset(self):
        self.port.write(bytes([RESET] * 5))
        self.port.flush()
        time.sleep(0.01)
        self.port.reset_input_buffer()

    def identify(self):
        self.port.write(bytes([ID]))
        return self.read_exact(4, timeout=1.0)

    def metadata(self):
        self.port.write(bytes([METADATA]))
        data = bytearray()
        while not self._complete(data):
            chunk = self.read_exact(1, timeout=1.0)
            if not chunk:
                raise IOError("metadata response timed out")
            data += chunk
        meta = parse_metadata(bytes(data))
        self.channels = meta.get(0x40, self.channels)
        self.mem_bytes = meta.get(0x21, self.mem_bytes)
        self.max_rate = meta.get(0x23, self.max_rate)
        return meta

    @staticmethod
    def _complete(data):
        i = 0
        while i < len(data):
            key = data[i]
            i += 1
            if key == 0:
                return i == len(data)
            kind = key >> 5
            if kind == 0:
                try:
                    i = data.index(0, i) + 1
                except ValueError:
                    return False
            else:
                i += 4 if kind == 1 else 1
        return False

    def capture(self, rate, samples, pre_percent, trigger, test_mode=False,
                groups=None, timeout=None):
        ngroups = self.channels // 8
        groups = list(range(ngroups)) if groups is None else groups
        # one byte per enabled group per sample; a single group is packed
        depth = self.mem_bytes // len(groups)
        n = min(max(4, (samples + 3) // 4 * 4), depth)
        mask, value, edge = trigger
        if mask:
            d = n - (n * pre_percent // 100) // 4 * 4
            d = max(4, min(n, d))
        else:
            d = n                               # trigger immediately
        divider = max(0, round(CLK_HZ / rate) - 1)

        disabled = sum(1 << g for g in range(4) if g not in groups)
        flags = (disabled << 2) | (FLAG_INT_TEST if test_mode else 0)

        self.reset()
        cmds = [
            long_cmd(TRIG_MASK, mask),
            long_cmd(TRIG_VALUE, value),
            long_cmd(TRIG_CONFIG, TRIG_START),
            long_cmd(TRIG_EDGE, edge),
            long_cmd(DIVIDER, divider),
        ]
        if n // 4 - 1 <= 0xFFFF:
            cmds.append(long_cmd(READ_DELAY, ((d // 4 - 1) << 16) | (n // 4 - 1)))
        else:
            cmds += [long_cmd(READ_COUNT, n // 4 - 1), long_cmd(DELAY_COUNT, d // 4 - 1)]
        cmds.append(long_cmd(FLAGS, flags))
        self.port.write(b"".join(cmds))
        self.port.write(bytes([RUN]))
        self.port.flush()

        bps = len(groups)
        # wait (possibly forever) for the first byte, then expect a steady stream
        first = self.read_exact(1, timeout=timeout)
        if not first:
            raise TimeoutError("no trigger before timeout")
        rest = self.read_exact(n * bps - 1, timeout=2.0)
        raw = first + rest
        if len(raw) != n * bps:
            raise IOError(f"short read: {len(raw)} of {n * bps} bytes")

        out = []
        for k in range(n):                      # data arrives newest first
            chunk = raw[k * bps:(k + 1) * bps]
            word = 0
            for j, g in enumerate(sorted(groups)):
                word |= chunk[j] << (8 * g)
            out.append(word)
        out.reverse()
        trig_index = n - d - 1 if mask else None
        rate_actual = CLK_HZ / (divider + 1)
        return out, trig_index, rate_actual


def write_vcd(path, samples, rate, channels, trig_index=None):
    period_ps = round(1e12 / rate)
    ids = [chr(33 + i) for i in range(channels)]
    trig_id = chr(33 + channels)
    with open(path, "w") as f:
        f.write("$date %s $end\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        f.write("$version Basys3 logic analyser $end\n$timescale 1ps $end\n")
        f.write("$scope module la $end\n")
        for i in range(channels):
            f.write(f"$var wire 1 {ids[i]} ch{i} $end\n")
        f.write(f"$var wire 1 {trig_id} trigger $end\n")
        f.write("$upscope $end\n$enddefinitions $end\n")
        prev = None
        for k, s in enumerate(samples):
            lines = []
            for i in range(channels):
                bit = (s >> i) & 1
                if prev is None or bit != (prev >> i) & 1:
                    lines.append(f"{bit}{ids[i]}")
            if prev is None:
                lines.append(f"{1 if trig_index == 0 else 0}{trig_id}")
            elif trig_index is not None and k in (trig_index, trig_index + 1):
                lines.append(f"{1 if k == trig_index else 0}{trig_id}")
            if lines:
                f.write(f"#{k * period_ps}\n" + "\n".join(lines) + "\n")
            prev = s
        f.write(f"#{len(samples) * period_ps}\n")


def write_csv(path, samples, rate, channels):
    with open(path, "w") as f:
        f.write("time_s," + ",".join(f"ch{i}" for i in range(channels)) + "\n")
        for k, s in enumerate(samples):
            bits = ",".join(str((s >> i) & 1) for i in range(channels))
            f.write(f"{k / rate:.9e},{bits}\n")


def open_port(args):
    try:
        import serial
    except ImportError:
        sys.exit("pyserial is required: pip install -r host/requirements.txt")
    return serial.Serial(args.port, args.baud, timeout=0.1)


def info(la, log=print):
    la.reset()
    ident = la.identify()
    log(f"id:       {ident!r}")
    meta = la.metadata()
    names = {0x01: "name", 0x02: "version", 0x21: "memory_bytes",
             0x23: "max_rate_hz", 0x40: "channels", 0x41: "protocol"}
    for key, val in meta.items():
        log(f"{names.get(key, hex(key)) + ':':<14}{val}")
    return ident, meta


def cmd_info(la, args):
    info(la)


def cmd_capture(la, args):
    la.metadata()
    trigger = parse_trigger(args.trigger, la.channels)
    chans = min(args.channels, la.channels)
    groups = sorted({(c // 8) for c in range(chans)})
    print("armed, waiting for trigger..." if trigger[0] else "capturing...", file=sys.stderr)
    samples, trig, rate = la.capture(parse_rate(args.rate), args.samples, args.pre,
                                     trigger, test_mode=args.test_pattern,
                                     groups=groups, timeout=args.timeout)
    out = args.output
    if out.endswith(".csv"):
        write_csv(out, samples, rate, chans)
    else:
        write_vcd(out, samples, rate, chans, trig)
    print(f"{len(samples)} samples at {rate / 1e6:g} MHz -> {out}"
          + (f" (trigger at sample {trig})" if trig is not None else ""), file=sys.stderr)


def selftest(la, log=print):
    """Capture the internal counter in each mode and check it; True if all pass."""
    la.metadata()
    ok = True
    ngroups = la.channels // 8
    modes = [(list(range(ngroups)), (1 << la.channels) - 1)]
    if ngroups > 1:
        modes.append(([0], 0xFF))
    for groups, mask in modes:
        for divider in (0, 1, 9, 99):
            rate = CLK_HZ / (divider + 1)
            # 8 channels: ask for the whole buffer so the packed depth is tested
            n = 4096 if len(groups) > 1 else la.mem_bytes
            samples, _, _ = la.capture(rate, n, 0, (0, 0, 0), test_mode=True,
                                       groups=groups)
            step = divider + 1
            bad = [k for k in range(1, len(samples))
                   if (samples[k] - samples[k - 1]) & mask != step & mask]
            status = "ok" if not bad else f"FAIL ({len(bad)} bad, first at {bad[0]})"
            log(f"{8 * len(groups):2d} ch, rate {rate / 1e6:8.3f} MHz: "
                f"{len(samples)} samples {status}")
            ok &= not bad
    return ok


def cmd_selftest(la, args):
    sys.exit(0 if selftest(la) else 1)


def run_terminal(port, baud, frame_bits):
    """Pipe stdin <-> the bridge until Ctrl-] (or EOF on a non-tty stdin)."""
    import os
    import select
    import threading

    stop = threading.Event()
    out = sys.stdout.buffer

    def reader():
        while not stop.is_set():
            data = port.read(4096)
            if data:
                out.write(data)
                out.flush()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    # pace writes so the FPGA's host->target buffer never overflows
    byte_rate = baud / frame_bits
    budget = SERIAL_FIFO // 2
    sent, start = 0, time.monotonic()

    fd = sys.stdin.fileno()
    tty = os.isatty(fd)
    old = None
    if tty:
        import termios
        import tty as ttymod
        old = termios.tcgetattr(fd)
        ttymod.setraw(fd)
    try:
        while True:
            if tty:
                select.select([fd], [], [])
            data = os.read(fd, 1024)
            if not data:
                time.sleep(max(0.2, (sent - (time.monotonic() - start) * byte_rate) / byte_rate))
                break
            if tty and b"\x1d" in data:            # Ctrl-]
                data = data[:data.index(b"\x1d")]
                port.write(data)
                break
            for i in range(0, len(data), 64):
                chunk = data[i:i + 64]
                backlog = sent - (time.monotonic() - start) * byte_rate
                if backlog < 0:
                    sent, start, backlog = 0, time.monotonic(), 0
                if backlog + len(chunk) > budget:
                    time.sleep((backlog + len(chunk) - budget) / byte_rate)
                port.write(chunk)
                sent += len(chunk)
    finally:
        if old is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        stop.set()
        thread.join(0.5)


def cmd_serial(la, args):
    if args.detach:
        la.serial_attach(serial_cfg_word(115200, enable=False), enter=False)
        print("serial port released", file=sys.stderr)
        return
    if args.exit:
        print("back in SUMP mode (serial port still attached)", file=sys.stderr)
        return
    if args.baud_target == "auto":
        print(f"measuring the baud rate on {args.header.upper()} pin {args.rx}...",
              file=sys.stderr)
        m = la.measure_baud(args.header, args.rx, args.detect_time)
        if m is None:
            sys.exit("no traffic on the RX pin; give the baud rate with -b")
        print(f"measured {m['raw']:.0f} baud ({m['edges']} edges) -> using {m['baud']}",
              file=sys.stderr)
        args.baud_target = m["baud"]
    word = serial_cfg_word(args.baud_target, args.header, args.tx, args.rx,
                           args.parity, args.stopbits)
    actual = CLK_HZ / (word & 0xFFFFF)
    if abs(actual - args.baud_target) / args.baud_target > 0.02:
        print(f"warning: baud is {actual:.0f}, {100 * (actual / args.baud_target - 1):+.1f}% off",
              file=sys.stderr)
    frame_bits = 10 + (args.parity.upper() != "N") + (args.stopbits == 2)
    if args.baud_target / frame_bits > args.baud / 10:
        print("warning: the target is faster than the USB link; received data will be lost",
              file=sys.stderr)
    la.serial_attach(word, enter=True)
    where = f"{args.header.upper()} TX pin {args.tx} / RX pin {args.rx}"
    settings = f"{actual:.0f} {8}{args.parity.upper()}{args.stopbits}"
    if args.no_term:
        print(f"bridge on {where}, {settings}. Open {args.port} at {args.baud} baud; "
              f"a break (or ./host/la.py serial --exit) returns to SUMP mode.",
              file=sys.stderr)
        return
    print(f"bridge on {where}, {settings}. Ctrl-] to quit.", file=sys.stderr)
    try:
        run_terminal(la.port, args.baud_target, frame_bits)
    finally:
        la.resync()
    print("\r\nback in SUMP mode (serial port still attached)", file=sys.stderr)


def cmd_baud(la, args):
    m = la.measure_baud(args.header, args.rx, args.time)
    if m is None:
        sys.exit(f"no edges on {args.header.upper()} pin {args.rx} in {args.time:g} s")
    print(f"{m['baud']} baud (measured {m['raw']:.0f}: shortest bit {m['clocks']} clocks, "
          f"{m['edges']} edges)")


def baud_arg(text):
    return "auto" if text.lower() == "auto" else int(text)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default=DEFAULT_PORT)
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="print device ID and metadata")
    sub.add_parser("selftest", help="capture the internal test pattern and verify it")

    cap = sub.add_parser("capture", help="capture to a VCD (or .csv) file")
    cap.add_argument("-o", "--output", default="capture.vcd")
    cap.add_argument("-r", "--rate", default="100M", help="sample rate, e.g. 100M, 2.5M, 500k")
    cap.add_argument("-n", "--samples", type=int, default=16384)
    cap.add_argument("-t", "--trigger", default="", help="e.g. 0=r,3=1")
    cap.add_argument("--pre", type=int, default=10, help="pre-trigger percentage")
    cap.add_argument("--channels", type=int, choices=(8, 16, 24, 32), default=8,
                     help="record channels 0-7 (default, up to 131072 samples), "
                          "0-15 (up to 65536), or 24/32 on a build with that many")
    cap.add_argument("--test-pattern", action="store_true",
                     help="sample the internal counter instead of the probes")
    cap.add_argument("--timeout", type=float, default=None,
                     help="give up if no trigger within this many seconds")

    ser = sub.add_parser("serial", help="USB-to-serial bridge on a Pmod header")
    ser.add_argument("-b", "--baud-target", type=baud_arg, default=115200, metavar="BAUD",
                     help="target baud rate (default 115200), or 'auto' to measure it "
                          "on the RX pin first")
    ser.add_argument("--detect-time", type=float, default=2.0, metavar="S",
                     help="how long -b auto listens (default 2 s)")
    ser.add_argument("--header", default="jc", type=str.lower, choices=sorted(HEADERS),
                     help="Pmod header (default jc; ja/jb share pins with the analyser)")
    ser.add_argument("--tx", type=int, default=2, help="Pmod pin driven by the board (default 2)")
    ser.add_argument("--rx", type=int, default=3, help="Pmod pin read by the board (default 3)")
    ser.add_argument("--parity", default="N", type=str.upper, choices=sorted(PARITY))
    ser.add_argument("--stopbits", type=int, default=1, choices=(1, 2))
    mode = ser.add_mutually_exclusive_group()
    mode.add_argument("--no-term", action="store_true",
                      help="attach and switch to bridge mode, then exit; use any terminal "
                           "at the USB link's baud rate")
    mode.add_argument("--exit", action="store_true",
                      help="only return to SUMP mode (the port stays attached)")
    mode.add_argument("--detach", action="store_true", help="release the header pins")

    bd = sub.add_parser("baud", help="measure a target's baud rate on a header pin")
    bd.add_argument("--header", default="jc", type=str.lower, choices=sorted(HEADERS))
    bd.add_argument("--rx", type=int, default=3, help="Pmod pin to watch (default 3)")
    bd.add_argument("-t", "--time", type=float, default=2.0,
                    help="seconds to listen (default 2; stops early on busy lines)")

    args = ap.parse_args()
    with open_port(args) as port:
        la = Analyser(port)
        la.resync()
        {"info": cmd_info, "capture": cmd_capture, "selftest": cmd_selftest,
         "serial": cmd_serial, "baud": cmd_baud}[args.cmd](la, args)


if __name__ == "__main__":
    main()
