"""Read and write the build parameters at the top of rtl/top.sv.

The parameter defaults in `module top #(...)` are the single source of truth:
every flow (Vivado, Yosys, Verilator, Icarus) picks them up without extra
plumbing, so the TUI edits them in place and leaves the rest of the file alone.
"""

import math
import os
import re

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOP_SV = os.path.join(ROOT, "rtl", "top.sv")
BITSTREAM = os.path.join(ROOT, "build", "top.bit")

# editable parameters, in the order the Build tab shows them
EDITABLE = ("CHANNELS", "ADDR_W", "BAUD", "FIFO_AW")
CHANNEL_CHOICES = (8, 16, 24, 32)
ADDR_W_RANGE = range(8, 19)
FIFO_AW_RANGE = range(6, 15)
BRAM_TILES = 50                 # XC7A35T: 50 x 36 Kb block RAM tiles

_HEADER = re.compile(r"module\s+top\s*#\((.*?)\)\s*\(", re.S)


def _set_line(line, name, value):
    """Replace NAME's default in one line, keeping a trailing comment's column."""
    m = re.match(rf"(\s*parameter\s+{name}\s*=\s*)([^,/]*?)(\s*)(,?)(\s*)(//.*)?$", line)
    if not m:
        return None
    head, old, _, comma, _, comment = m.groups()
    if not comment:
        return f"{head}{value}{comma}"
    width = len(line) - len(head) - len(comment)     # value, comma and padding
    body = f"{value}{comma}"
    return f"{head}{body}{' ' * max(1, width - len(body))}{comment}"


def _header_span(text):
    m = _HEADER.search(text)
    if not m:
        raise ValueError("could not find 'module top #(' in top.sv")
    return m.start(1), m.end(1)


def _to_int(expr):
    expr = expr.strip().replace("_", "")
    try:
        return int(expr, 0)
    except ValueError:
        return None                 # an expression such as CLK_HZ / 1000


def read_params(path=TOP_SV):
    """Return {name: int or None} for every parameter of module top."""
    with open(path) as f:
        text = f.read()
    a, b = _header_span(text)
    header = text[a:b]
    out = {}
    for m in re.finditer(r"\bparameter\s+(\w+)\s*=\s*([^,\n]*?)\s*(?:,|//|\n)", header):
        out[m.group(1)] = _to_int(m.group(2))
    return out


def write_params(values, path=TOP_SV):
    """Set the default of each named parameter; other text is untouched."""
    with open(path) as f:
        text = f.read()
    a, b = _header_span(text)
    lines = text[a:b].split("\n")
    for name, val in values.items():
        for i, line in enumerate(lines):
            new = _set_line(line, name, _fmt(name, val))
            if new is not None:
                lines[i] = new
                break
        else:
            raise ValueError(f"parameter {name} not found in module top")
    with open(path, "w") as f:
        f.write(text[:a] + "\n".join(lines) + text[b:])


def _fmt(name, val):
    val = int(val)
    if name in ("BAUD", "CLK_HZ") and val >= 10_000:
        return f"{val:_}"
    return str(val)


class Derived:
    """Figures that follow from a parameter set, plus problems with it."""

    def __init__(self, p):
        self.errors, self.warnings = [], []
        clk = p.get("CLK_HZ") or 100_000_000
        ch, aw, baud, faw = p["CHANNELS"], p["ADDR_W"], p["BAUD"], p["FIFO_AW"]
        if ch not in CHANNEL_CHOICES:
            self.errors.append("CHANNELS must be 8, 16, 24 or 32")
        if aw not in ADDR_W_RANGE:
            self.errors.append(f"ADDR_W must be {ADDR_W_RANGE.start}-{ADDR_W_RANGE.stop - 1}")
        if faw not in FIFO_AW_RANGE:
            self.errors.append(f"FIFO_AW must be {FIFO_AW_RANGE.start}-{FIFO_AW_RANGE.stop - 1}")
        self.depth = 1 << aw
        # a 16-channel build packs two 8-channel samples per word
        self.depth_8ch = self.depth * 2 if ch == 16 else self.depth
        self.mem_bytes = (ch // 8) << aw
        self.cpb = clk // baud if baud else 0
        if self.cpb < 8:
            self.errors.append("BAUD too high: need at least 8 clocks per bit")
            self.baud_actual, self.baud_err = 0, 0.0
        else:
            self.baud_actual = clk / self.cpb
            self.baud_err = self.baud_actual / baud - 1
            if abs(self.baud_err) > 0.02:
                self.warnings.append(f"BAUD is {self.baud_err:+.1%} off; pick CLK_HZ / n")
        self.upload_s = self.mem_bytes * 10 / baud if baud else 0
        # block RAM estimate (RAMB36 = 32 Kb of data); halves for small arrays
        sample = max(0.5, math.ceil(ch * self.depth / 16384) / 2)
        fifo = 2 * max(0.5, math.ceil(8 * (1 << faw) / 16384) / 2)
        self.bram = sample + fifo
        if self.bram > BRAM_TILES:
            self.errors.append(f"needs about {self.bram:g} BRAM tiles; the XC7A35T has {BRAM_TILES}")
        elif self.bram > BRAM_TILES * 0.9:
            self.warnings.append("block RAM is nearly full; routing may struggle")
        if ch >= 24:
            self.warnings.append("channels 16-23 are JC, which carries the demo counter")


def newest_source_mtime():
    newest = 0.0
    for sub in ("rtl", os.path.join("rtl", "headers"), "constr"):
        d = os.path.join(ROOT, sub)
        for name in os.listdir(d):
            if name.endswith((".sv", ".v", ".vh", ".xdc")):
                newest = max(newest, os.path.getmtime(os.path.join(d, name)))
    return newest


def bitstream_status():
    """'missing', 'stale' (sources newer) or 'current'."""
    if not os.path.exists(BITSTREAM):
        return "missing"
    return "stale" if newest_source_mtime() > os.path.getmtime(BITSTREAM) else "current"
