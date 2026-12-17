#!/usr/bin/env python3
"""Decode SPI, I2C or UART traffic from a capture written by la.py.

Reads a VCD or CSV capture, measures the bus rate (SPI SCK, I2C SCL or the
UART baud rate) and prints the decoded bytes, grouped into messages.

Examples:
    ./host/decode.py spi  cap.vcd --sck 0 --mosi 1 --miso 2 --cs 3
    ./host/decode.py spi  cap.vcd --sck 0 --mosi 1 --mode 3 --lsb-first
    ./host/decode.py i2c  cap.vcd --scl 0 --sda 1
    ./host/decode.py uart cap.vcd --rx 0 --tx 1
    ./host/decode.py uart cap.csv --rx 4 --baud 9600 --parity even --frames

Channels are given as a number (ch3 -> 3) or as the signal name in the file.
SPI chip select is active low unless --cs-active-high is given; without
--cs, frames are split where SCK stops for a while.  Without --mode, CPOL is
taken from the idle level of SCK and CPHA is 0.  Without --baud, the UART
bit time is measured from the shortest pulses on the line and snapped to a
standard rate when it is within 1.5% of one.  A burst so short that no
pulse is a single bit is handled by checking that every pulse is a whole
number of bits; pass --baud if the guess is wrong.
"""

import argparse
import bisect
import json
import math
import statistics
import sys

STANDARD_BAUDS = (300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 31250,
                  38400, 57600, 74880, 115200, 128000, 230400, 250000, 256000,
                  460800, 500000, 576000, 921600, 1000000, 1500000, 2000000,
                  3000000, 4000000)


# ---------------------------------------------------------------- captures

class Signal:
    """One digital channel stored as its initial level and its transitions."""

    def __init__(self, name, initial, times, values):
        self.name = name
        self.initial = initial
        self.times = times          # transition times in seconds, ascending
        self.values = values        # level after each transition

    def at(self, t):
        """Level at time t, including a transition exactly at t."""
        i = bisect.bisect_right(self.times, t) - 1
        return self.values[i] if i >= 0 else self.initial

    def edges(self, rising):
        want = 1 if rising else 0
        return [t for t, v in zip(self.times, self.values) if v == want]


class Capture:
    def __init__(self, signals, start, end, period):
        self.signals = signals      # name -> Signal, in file order
        self.start = start
        self.end = end
        self.period = period        # sample period in seconds, or None

    @property
    def sample_rate(self):
        return 1 / self.period if self.period else None

    def channel(self, spec):
        """Look a channel up by number (3 or ch3) or by its name."""
        if spec is None:
            return None
        names = list(self.signals)
        if spec in self.signals:
            return self.signals[spec]
        if spec.isdigit():
            if f"ch{spec}" in self.signals:
                return self.signals[f"ch{spec}"]
            if int(spec) < len(names):
                return self.signals[names[int(spec)]]
        raise SystemExit(f"no channel '{spec}' in capture (have: {', '.join(names)})")


def _build(names, rows_or_changes, start, end, period):
    sigs = {}
    for name, (initial, changes) in zip(names, rows_or_changes):
        times, values, cur = [], [], initial
        for t, v in changes:
            if v != cur:
                times.append(t)
                values.append(v)
                cur = v
        sigs[name] = Signal(name, initial, times, values)
    return Capture(sigs, start, end, period)


_UNITS = {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}


def load_vcd(path):
    with open(path) as f:
        tokens = f.read().split()
    ids, names, scale = {}, [], 1e-12
    i = 0
    while i < len(tokens):              # header
        tok = tokens[i]
        if tok == "$timescale":
            j = tokens.index("$end", i)
            text = "".join(tokens[i + 1:j])
            num = text.rstrip("afmnpsu")
            scale = float(num or 1) * _UNITS[text[len(num):]]
            i = j + 1
        elif tok == "$var":
            j = tokens.index("$end", i)
            width, ident, name = int(tokens[i + 2]), tokens[i + 3], tokens[i + 4]
            if width == 1 and name != "trigger":
                ids.setdefault(ident, []).append(name)
                names.append(name)
            i = j + 1
        elif tok == "$enddefinitions":
            i = tokens.index("$end", i) + 1
            break
        else:
            i += 1

    changes = {n: [] for n in names}
    initial = {}
    now, first, stamps = 0, None, []
    for tok in tokens[i:]:
        c = tok[0]
        if c == "#":
            now = int(tok[1:])
            if first is None:
                first = now
            stamps.append(now)
        elif c in "01xXzZ" and tok[1:] in ids:
            v = 1 if c == "1" else 0
            for name in ids[tok[1:]]:
                if name not in initial:
                    initial[name] = v
                else:
                    changes[name].append((now * scale, v))
    first = first or 0
    # la.py writes a timestamp only where something changes, all on the
    # sample grid, so their common divisor is the sample period
    step = 0
    for a, b in zip(stamps, stamps[1:]):
        step = math.gcd(step, b - a)
    period = step * scale if step else None
    data = [(initial.get(n, 0), changes[n]) for n in names]
    return _build(names, data, first * scale, now * scale, period)


def load_csv(path, sample_rate=None):
    with open(path) as f:
        header = [h.strip() for h in f.readline().split(",")]
        rows = [line.split(",") for line in f if line.strip()]
    has_time = header[0].lower().startswith("time")
    names = header[1:] if has_time else header
    if has_time:
        times = [float(r[0]) for r in rows]
        rows = [r[1:] for r in rows]
    else:
        if not sample_rate:
            raise SystemExit("CSV has no time column: pass --sample-rate")
        times = [k / sample_rate for k in range(len(rows))]
    period = times[1] - times[0] if len(times) > 1 else None
    data = []
    for c in range(len(names)):
        col = [int(r[c]) for r in rows]
        data.append((col[0], list(zip(times[1:], col[1:]))))
    end = times[-1] + (period or 0)
    return _build(names, data, times[0], end, period)


def load(path, sample_rate=None):
    if path.lower().endswith(".csv"):
        return load_csv(path, sample_rate)
    return load_vcd(path)


# ------------------------------------------------------------ rate finding

def clock_period(edges):
    """Mean period of a burst clock, from the times of same-direction edges.

    Gaps between bursts are left out: only intervals under 1.5x the median
    count, and their mean gives a finer value than the sample period.
    """
    d = [b - a for a, b in zip(edges, edges[1:]) if b > a]
    if not d:
        return None
    med = statistics.median(d)
    good = [x for x in d if x < 1.5 * med]
    return sum(good) / len(good)


def uart_bit_time(sig, sample_period=None):
    """Bit time of a UART line from the widths of the pulses on it.

    Returns (bit_time, k) where k says the shortest pulse was k bits long
    (more than 1 only for short bursts with no single-bit pulse).
    """
    widths = [b - a for a, b in zip(sig.times, sig.times[1:]) if b > a]
    if not widths:
        return None, 1
    shortest = min(widths)
    best = None
    for k in (1, 2, 3):
        t = shortest / k
        # Refine against short pulses first, where rounding to whole bits is
        # safe even with a coarse first guess, then against longer ones.
        for limit in (3 * k, 12, 12):
            num = den = 0
            for w in widths:
                n = round(w / t)
                if 1 <= n <= limit:
                    num += w
                    den += n
            t = num / den
        # Every pulse within a frame is a whole number of bits; idle gaps
        # between frames need not be, so allow a few misfits.
        tol = max(0.2 * t, 1.5 * (sample_period or 0))
        short = [w for w in widths if round(w / t) <= 12]
        fit = sum(abs(w - round(w / t) * t) <= tol for w in short)
        if fit >= 0.9 * len(short):
            return t, k
        best = best or (t, k)
    return best


def snap_baud(measured):
    best = min(STANDARD_BAUDS, key=lambda b: abs(b - measured))
    return best if abs(best - measured) / best < 0.015 else None


def fmt_hz(hz):
    for div, unit in ((1e6, "MHz"), (1e3, "kHz")):
        if hz >= div:
            return f"{hz / div:.4g} {unit}"
    return f"{hz:.4g} Hz"


def fmt_time(t):
    return f"{t * 1e6:12.3f} us"


def check_sampling(cap, bus_hz, warnings, what):
    if cap.sample_rate and bus_hz and cap.sample_rate < 3.9 * bus_hz:
        warnings.append(f"sample rate {fmt_hz(cap.sample_rate)} is under 4x the "
                        f"{what} ({fmt_hz(bus_hz)}): decoding may be unreliable")


# --------------------------------------------------------------------- SPI

def decode_spi(cap, sck, mosi=None, miso=None, cs=None, mode=None, bits=8,
               lsb_first=False, cs_active_high=False):
    warnings = []
    cs_on = 1 if cs_active_high else 0

    # frame windows
    if cs is not None:
        windows, start = [], cap.start if cs.initial == cs_on else None
        for t, v in zip(cs.times, cs.values):
            if v == cs_on:
                start = t
            elif start is not None:
                windows.append((start, t))
                start = None
        if start is not None:
            windows.append((start, cap.end))
    else:
        windows = [(cap.start, cap.end)]

    if mode is None:
        cpol = sck.at(windows[0][0]) if windows else sck.initial
        cpha = 0
    else:
        cpol, cpha = mode >> 1, mode & 1
    mode = cpol << 1 | cpha
    sample_rising = cpol == cpha

    rising = sck.edges(True)
    period = clock_period(rising)
    freq = 1 / period if period else None
    check_sampling(cap, freq, warnings, "SCK rate")
    sample_edges = sck.edges(sample_rising)

    if cs is None and period:
        # split where SCK stops for more than 4 clock periods
        windows, first, prev = [], None, None
        for t in sample_edges:
            if prev is not None and t - prev > 4 * period:
                windows.append((first, prev))
                first = None
            if first is None:
                first = t
            prev = t
        if first is not None:
            windows.append((first, prev))

    lines = [("mosi", mosi), ("miso", miso)]
    frames = []
    for w0, w1 in windows:
        inside = cs is not None
        lo = bisect.bisect_right(sample_edges, w0) if inside else \
            bisect.bisect_left(sample_edges, w0)
        hi = bisect.bisect_left(sample_edges, w1) if inside else \
            bisect.bisect_right(sample_edges, w1)
        edges = sample_edges[lo:hi]
        frame = {"start": w0, "end": w1, "words": []}
        for k in range(0, len(edges), bits):
            group = edges[k:k + bits]
            word = {"time": group[0]}
            for key, sig in lines:
                if sig is None:
                    continue
                v = 0
                for j, t in enumerate(group):
                    b = sig.at(t)
                    v |= b << j if lsb_first else b << (len(group) - 1 - j)
                word[key] = v
            if len(group) < bits:
                word["partial_bits"] = len(group)
                warnings.append(f"frame at {w0 * 1e6:.3f} us ends with "
                                f"{len(group)} of {bits} bits")
            frame["words"].append(word)
        if frame["words"]:
            frames.append(frame)

    return {"protocol": "spi", "mode": mode, "cpol": cpol, "cpha": cpha,
            "bits": bits, "lsb_first": lsb_first, "sck_hz": freq,
            "frames": frames, "warnings": warnings}


def print_spi(res, show_frames):
    print(f"SPI mode {res['mode']} (CPOL={res['cpol']} CPHA={res['cpha']}), "
          f"{res['bits']}-bit words, {'LSB' if res['lsb_first'] else 'MSB'} first")
    print(f"SCK: {fmt_hz(res['sck_hz']) if res['sck_hz'] else 'no clock found'}")
    print(f"{len(res['frames'])} frame(s)\n")
    width = (res["bits"] + 3) // 4
    for n, fr in enumerate(res["frames"]):
        print(f"[{n}] {fmt_time(fr['start'])}  {len(fr['words'])} word(s)")
        for key in ("mosi", "miso"):
            if key in fr["words"][0]:
                vals = " ".join(f"{w[key]:0{width}X}" for w in fr["words"])
                print(f"    {key.upper():4s} {vals}")
        if show_frames:
            for w in fr["words"]:
                parts = [f"{k.upper()}=0x{w[k]:0{width}X}" for k in ("mosi", "miso") if k in w]
                extra = f"  ({w['partial_bits']} bits)" if "partial_bits" in w else ""
                print(f"      {fmt_time(w['time'])}  " + "  ".join(parts) + extra)


# --------------------------------------------------------------------- I2C

def decode_i2c(cap, scl, sda):
    warnings = []
    rising = scl.edges(True)
    period = clock_period(rising)
    freq = 1 / period if period else None
    check_sampling(cap, freq, warnings, "SCL rate")

    events = sorted([(t, 0, v) for t, v in zip(scl.times, scl.values)] +
                    [(t, 1, v) for t, v in zip(sda.times, sda.values)])
    s_scl, s_sda = scl.initial, sda.initial
    transactions, cur, seg, bits = [], None, None, []
    addr_next = False
    ten_bit_hi = None

    def new_segment(t, repeated):
        nonlocal seg, bits, addr_next
        seg = {"time": t, "repeated": repeated, "address": None, "read": None,
               "addr_ack": None, "data": [], "acks": []}
        cur["segments"].append(seg)
        bits, addr_next = [], True

    # Changes at the same instant: SCL first, so a data change on a falling
    # SCL edge is not taken for a START or STOP.
    for t, ch, v in events:
        if ch == 0:
            prev, s_scl = s_scl, v
            if cur is None or not (prev == 0 and v == 1):
                continue
            bits.append(s_sda)
            if len(bits) < 9:
                continue
            byte = int("".join(map(str, bits[:8])), 2)
            ack = bits[8] == 0
            bits = []
            if addr_next:
                addr_next = False
                seg["read"] = bool(byte & 1)
                seg["addr_ack"] = ack
                if byte >> 3 == 0b11110:           # 10-bit address prefix
                    hi = (byte >> 1) & 3
                    if seg["read"]:
                        seg["address"] = ten_bit_hi if ten_bit_hi is not None else hi << 8
                        seg["ten_bit"] = True
                    else:
                        seg["address"] = ("10bit", hi)
                        ten_bit_hi = None
                else:
                    seg["address"] = byte >> 1
            elif isinstance(seg["address"], tuple) and not seg["data"]:
                seg["address"] = (seg["address"][1] << 8) | byte
                ten_bit_hi = seg["address"]
                seg["ten_bit"] = True
            else:
                seg["data"].append(byte)
                seg["acks"].append(ack)
        else:
            prev, s_sda = s_sda, v
            if s_scl != 1:
                continue
            if v == 0:                              # START / repeated START
                if cur is None:
                    cur = {"start": t, "end": None, "segments": []}
                    transactions.append(cur)
                    new_segment(t, False)
                else:
                    if len(bits) > 1:     # one SCL rise precedes Sr/STOP
                        warnings.append(f"repeated START at {t * 1e6:.3f} us "
                                        f"after {len(bits)} stray bit(s)")
                    new_segment(t, True)
            elif cur is not None:                   # STOP
                if len(bits) > 1:
                    warnings.append(f"STOP at {t * 1e6:.3f} us after "
                                    f"{len(bits)} stray bit(s)")
                cur["end"] = t
                cur, seg, bits = None, None, []
    if cur is not None:
        warnings.append("capture ends inside a transaction (no STOP)")

    for tr in transactions:
        for s in tr["segments"]:
            if isinstance(s["address"], tuple):
                s["address"] = None
                warnings.append("10-bit address prefix without its second byte")
    return {"protocol": "i2c", "scl_hz": freq, "transactions": transactions,
            "warnings": warnings}


def print_i2c(res, show_frames):
    print(f"I2C SCL: {fmt_hz(res['scl_hz']) if res['scl_hz'] else 'no clock found'}")
    print(f"{len(res['transactions'])} transaction(s)\n")
    for n, tr in enumerate(res["transactions"]):
        parts = []
        for s in tr["segments"]:
            if s["address"] is None:
                parts.append("(no address)")
                continue
            w = 3 if s.get("ten_bit") else 2
            txt = f"{'R' if s['read'] else 'W'} 0x{s['address']:0{w}X}"
            if not s["addr_ack"]:
                txt += " NACK"
            if s["data"]:
                data = " ".join(f"{b:02X}" + ("" if a else "*")
                                for b, a in zip(s["data"], s["acks"]))
                txt += f": {data}"
            parts.append(txt)
        stop = "" if tr["end"] is not None else "  (no STOP)"
        print(f"[{n}] {fmt_time(tr['start'])}  " + " | ".join(parts) + stop)
        if show_frames:
            for s in tr["segments"]:
                kind = "Sr" if s["repeated"] else "S "
                addr = "none" if s["address"] is None else f"0x{s['address']:02X}"
                print(f"      {fmt_time(s['time'])}  {kind} addr={addr} "
                      f"{'read' if s['read'] else 'write'} "
                      f"{'ACK' if s['addr_ack'] else 'NACK'}")
                for b, a in zip(s["data"], s["acks"]):
                    print(f"                       0x{b:02X} {'ACK' if a else 'NACK'}")
    if any(not a for tr in res["transactions"] for s in tr["segments"] for a in s["acks"]):
        print("\n* = NACK")


# -------------------------------------------------------------------- UART

def decode_uart_line(cap, sig, baud=None, bits=8, parity="none", stop=1.0,
                     invert=False, gap_bits=10):
    warnings = []
    idle = 0 if invert else 1
    measured = None
    bit_time, k = uart_bit_time(sig, cap.period)
    if bit_time:
        measured = 1 / bit_time
        if k > 1:
            warnings.append(f"no single-bit pulses seen: shortest pulse taken as "
                            f"{k} bits (pass --baud to override)")
    if baud is None:
        if measured is None:
            return {"name": sig.name, "baud": None, "measured_baud": None,
                    "frames": [], "messages": [], "warnings": ["no activity"]}
        baud = snap_baud(measured) or measured
    T = 1 / baud
    check_sampling(cap, baud, warnings, "baud rate")

    npar = 0 if parity == "none" else 1
    starts = sig.edges(rising=bool(invert))     # idle -> active edges
    frames, ready = [], cap.start
    for te in starts:
        if te < ready:
            continue
        if sig.at(te + 0.5 * T) == idle:
            continue                             # glitch, not a start bit
        last = te + (1 + bits + npar + stop - 0.5) * T
        if last > cap.end:
            warnings.append(f"frame at {te * 1e6:.3f} us cut off by end of capture")
            break
        level = lambda k: sig.at(te + (k + 0.5) * T) ^ invert
        value = 0
        for k in range(bits):
            value |= level(1 + k) << k
        fr = {"time": te, "value": value}
        if npar:
            p = level(1 + bits)
            ones = bin(value).count("1") + p
            if ones % 2 != (0 if parity == "even" else 1):
                fr["parity_error"] = True
        stops_ok = all(level(1 + bits + npar + k) == 1 for k in range(int(stop)))
        if stop % 1:
            stops_ok &= sig.at(last) ^ invert == 1
        if not stops_ok:
            fr["framing_error"] = True
            if value == 0:
                fr["break"] = True
        frames.append(fr)
        ready = last

    messages, msg, prev_end = [], None, None
    frame_time = (1 + bits + npar + stop) * T
    for fr in frames:
        if msg is None or fr["time"] - prev_end > gap_bits * T:
            msg = {"time": fr["time"], "bytes": []}
            messages.append(msg)
        msg["bytes"].append(fr["value"])
        prev_end = fr["time"] + frame_time
    return {"name": sig.name, "baud": baud, "measured_baud": measured,
            "frames": frames, "messages": messages, "warnings": warnings}


def decode_uart(cap, lines, **kw):
    return {"protocol": "uart", "lines": [decode_uart_line(cap, s, **kw) for s in lines],
            "warnings": []}


def ascii_text(data):
    esc = {9: "\\t", 10: "\\n", 13: "\\r", 0: "\\0"}
    return "".join(esc.get(b) or (chr(b) if 32 <= b < 127 else ".") for b in data)


def print_uart(res, show_frames, cfg):
    print(f"UART {cfg['bits']}{cfg['parity'][0].upper()}{cfg['stop']:g}"
          + (" inverted" if cfg["invert"] else ""))
    for line in res["lines"]:
        print()
        label = line["label"]
        if line["baud"] is None:
            print(f"{label}: no activity")
            continue
        meas = line["measured_baud"]
        desc = f"{line['baud']:.0f} baud"
        if meas is not None:
            desc += f" (measured {meas:.0f})"
        print(f"{label}: {desc}, {len(line['frames'])} byte(s), "
              f"{len(line['messages'])} message(s)")
        for n, m in enumerate(line["messages"]):
            hexs = " ".join(f"{b:02X}" for b in m["bytes"])
            print(f"  [{n}] {fmt_time(m['time'])}  {hexs}")
            print(f"      {'':15s}  \"{ascii_text(m['bytes'])}\"")
        errs = [f for f in line["frames"] if "framing_error" in f or "parity_error" in f]
        if errs:
            print(f"  {len(errs)} byte(s) with errors")
        if show_frames:
            for f in line["frames"]:
                flags = [k.replace("_", " ") for k in ("parity_error", "framing_error", "break")
                         if f.get(k)]
                print(f"      {fmt_time(f['time'])}  0x{f['value']:02X} "
                      f"'{ascii_text([f['value']])}'" + (f"  {', '.join(flags)}" if flags else ""))


# --------------------------------------------------------------------- CLI

def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("capture", help="VCD or CSV file from la.py")
    common.add_argument("--sample-rate", type=float,
                        help="sample rate in Hz, for a CSV with no time column")
    common.add_argument("--frames", action="store_true",
                        help="also list every word/byte with its time")
    common.add_argument("--json", action="store_true", help="print the result as JSON")

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="protocol", required=True)

    spi = sub.add_parser("spi", parents=[common], help="decode SPI")
    spi.add_argument("--sck", required=True)
    spi.add_argument("--mosi")
    spi.add_argument("--miso")
    spi.add_argument("--cs", help="chip select (active low unless --cs-active-high)")
    spi.add_argument("--cs-active-high", action="store_true")
    spi.add_argument("--mode", type=int, choices=range(4),
                     help="SPI mode 0-3 (default: CPOL from SCK idle level, CPHA 0)")
    spi.add_argument("--bits", type=int, default=8, help="bits per word (default 8)")
    spi.add_argument("--lsb-first", action="store_true")

    i2c = sub.add_parser("i2c", parents=[common], help="decode I2C")
    i2c.add_argument("--scl", required=True)
    i2c.add_argument("--sda", required=True)

    uart = sub.add_parser("uart", parents=[common], help="decode UART (one or two lines)")
    uart.add_argument("--rx", help="receive line (or any one line)")
    uart.add_argument("--tx", help="transmit line")
    uart.add_argument("--baud", type=float, help="baud rate (default: measure it)")
    uart.add_argument("--bits", type=int, default=8, choices=range(5, 10))
    uart.add_argument("--parity", default="none", choices=("none", "even", "odd"))
    uart.add_argument("--stop", type=float, default=1.0, choices=(1.0, 1.5, 2.0))
    uart.add_argument("--invert", action="store_true", help="idle-low (inverted) line")
    uart.add_argument("--gap", type=float, default=10,
                      help="idle bit times that end a message (default 10)")

    args = ap.parse_args(argv)
    cap = load(args.capture, args.sample_rate)

    if args.protocol == "spi":
        if not (args.mosi or args.miso):
            ap.error("spi needs --mosi and/or --miso")
        res = decode_spi(cap, cap.channel(args.sck), cap.channel(args.mosi),
                         cap.channel(args.miso), cap.channel(args.cs), args.mode,
                         args.bits, args.lsb_first, args.cs_active_high)
        printer = lambda: print_spi(res, args.frames)
    elif args.protocol == "i2c":
        res = decode_i2c(cap, cap.channel(args.scl), cap.channel(args.sda))
        printer = lambda: print_i2c(res, args.frames)
    else:
        named = [(lbl, spec) for lbl, spec in (("RX", args.rx), ("TX", args.tx)) if spec]
        if not named:
            ap.error("uart needs --rx and/or --tx")
        cfg = dict(baud=args.baud, bits=args.bits, parity=args.parity,
                   stop=args.stop, invert=args.invert)
        res = decode_uart(cap, [cap.channel(s) for _, s in named], gap_bits=args.gap, **cfg)
        for (lbl, _), line in zip(named, res["lines"]):
            line["label"] = f"{lbl} ({line['name']})"
        printer = lambda: print_uart(res, args.frames, cfg)

    res["sample_rate_hz"] = cap.sample_rate
    if args.json:
        json.dump(res, sys.stdout, indent=2)
        print()
    else:
        if cap.sample_rate:
            print(f"capture: {cap.sample_rate / 1e6:g} MS/s, "
                  f"{(cap.end - cap.start) * 1e3:.3f} ms")
        printer()
    warnings = res["warnings"] + [w for line in res.get("lines", []) for w in line["warnings"]]
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return res


if __name__ == "__main__":
    main()
