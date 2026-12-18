"""Textual front end for the Basys 3 debug machine.

Tabs:
  Build    edit the build parameters in rtl/top.sv; lint, simulate, build and program
  Capture  run the analyser (via la.py), list captures, open them in a wave viewer
  Serial   the USB-to-serial bridge: live receive log and a send line
"""

import asyncio
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import queue

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.widgets import (Button, Checkbox, DataTable, Footer, Input, Label, Log,
                             RichLog, Select, Static, TabbedContent, TabPane)

import la

from . import rtlconfig
from .board import Board, TextDecoder, hexdump, parse_escapes

ROOT = rtlconfig.ROOT
HOST = os.path.join(ROOT, "host")
SCRIPTS = os.path.join(ROOT, "scripts")
CAPTURES = os.path.join(ROOT, "captures")
SETTINGS = os.path.join(ROOT, ".la-tui.json")

RATES = ["100M", "50M", "25M", "20M", "10M", "5M", "2M", "1M", "500k", "200k",
         "100k", "50k", "20k", "10k", "5k", "1k"]
BAUDS = [300, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800,
         921600, 1000000, 2000000, 3000000]
PMOD_PINS = [1, 2, 3, 4, 7, 8, 9, 10]
MIN_WIDTH, MIN_HEIGHT = 110, 36         # below this the forms and logs don't fit
LINE_ENDINGS = {"none": b"", "LF": b"\n", "CR": b"\r", "CRLF": b"\r\n"}


def find_tools():
    """Which external programs exist, with OSS CAD Suite on the PATH."""
    script = (f'source "{SCRIPTS}/oss-cad-common.sh" >/dev/null 2>&1; '
              'for t in gtkwave surfer pulseview openFPGALoader yosys verilator iverilog '
              'nextpnr-xilinx; do command -v "$t" >/dev/null 2>&1 && echo "$t"; done')
    try:
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    tools = set(out.split())
    vivado = os.environ.get("VIVADO") or ""
    if not vivado:
        import glob
        import shutil
        vivado = shutil.which("vivado") or ""
        if not vivado:
            found = sorted(glob.glob("/tools/Xilinx/Vivado/*/bin/vivado")
                           + glob.glob("/opt/Xilinx/Vivado/*/bin/vivado"))
            vivado = found[-1] if found else ""
    if vivado:
        tools.add("vivado")
    return tools


def load_settings():
    try:
        with open(SETTINGS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def style_line(line):
    t = Text(line)
    low = line.lower()
    if "error" in low or "fail" in low:
        t.stylize("red")
    elif "warning" in low:
        t.stylize("yellow")
    elif line.startswith("PASS") or "written to" in low:
        t.stylize("green")
    return t


class Form(Grid):
    """Two-column label / field grid."""


def CSelect(*a, **k):
    return Select(*a, compact=True, **k)


def CInput(*a, **k):
    return Input(*a, compact=True, **k)


def CCheckbox(*a, **k):
    return Checkbox(*a, compact=True, **k)


class DebugApp(App):
    TITLE = "Basys 3 debug machine"
    CSS = """
    Screen { layers: base cover; }
    #too-small { layer: cover; dock: top; width: 100%; height: 100%; display: none;
                 content-align: center middle; text-align: center; background: $background; }
    #topbar { height: 1; padding: 0 1; background: $boost; margin-bottom: 1; }
    #topbar Label { padding: 0 1 0 0; }
    #port { width: 20; }
    #status { width: 1fr; padding: 0 0 0 2; }
    TabbedContent { height: 1fr; }
    TabPane { padding: 1 1 0 1; }
    Form { grid-size: 2; grid-columns: 14 1fr; grid-rows: 1; grid-gutter: 1 0;
           height: auto; margin-bottom: 1; }
    .side { width: 48; height: 100%; padding-right: 2; }
    .main { width: 1fr; height: 100%; }
    .buttons { height: auto; margin-bottom: 1; }
    .buttons Button { margin: 0 1 0 0; min-width: 8; }
    .side Checkbox { margin-bottom: 1; }
    #derived { height: auto; margin-bottom: 1; }
    #build-log, #cap-table, #ser-log { height: 1fr; border: round $panel; }
    #cap-log { height: 14; border: round $panel; }
    #ser-send-row { height: 1; margin-top: 1; }
    #ser-send { width: 1fr; }
    #ser-eol { width: 10; margin: 0 1; }
    #ser-status { height: auto; }
    #viewer { width: 16; }
    .main > .buttons Select, .main > .buttons Input { margin: 1 1 0 0; }
    #decode-args { width: 1fr; }
    """
    BINDINGS = [
        Binding("f1", "tab('build')", "Build"),
        Binding("f2", "tab('capture')", "Capture"),
        Binding("f3", "tab('serial')", "Serial"),
        Binding("ctrl+r", "capture", "Capture now"),
        Binding("ctrl+c", "quit_twice", "Quit (twice)", key_display="^c ^c", priority=True),
    ]

    def __init__(self, port=None):
        super().__init__()
        self.settings = load_settings()
        if port:
            self.settings["port"] = port
        self.tools = find_tools()
        self.params = rtlconfig.read_params()
        self.rxq = queue.Queue()
        self.board = Board(on_rx=self.rxq.put, on_event=lambda t: self.rxq.put(("event", t)))
        self.job = None                     # running build subprocess
        self.cancel_evt = None              # cancels a waiting capture
        self.decoder = TextDecoder()
        self.rx_count = 0
        self.hex_offset = 0

    # ================================================================ layout
    def compose(self) -> ComposeResult:
        s = self.settings
        yield Static(id="too-small")
        with Horizontal(id="topbar"):
            yield Label("Port")
            yield CInput(s.get("port", la.DEFAULT_PORT), id="port")
            yield Static(id="status")
        with TabbedContent(initial=s.get("tab", "capture")):
            with TabPane("Build (F1)", id="build"):
                yield from self.compose_build()
            with TabPane("Capture (F2)", id="capture"):
                yield from self.compose_capture()
            with TabPane("Serial (F3)", id="serial"):
                yield from self.compose_serial()
        yield Footer()

    def compose_build(self):
        p = self.params
        with Horizontal():
            with Vertical(classes="side"):
                with Form():
                    yield Label("Channels")
                    yield CSelect([(f"{c} ({' '.join('JA JB JC JXADC'.split()[:c // 8])})", c)
                                  for c in rtlconfig.CHANNEL_CHOICES],
                                 value=p.get("CHANNELS", 16), allow_blank=False, id="p-CHANNELS")
                    yield Label("Depth")
                    yield CSelect([(f"ADDR_W {a}: {1 << a:,} samples", a)
                                  for a in rtlconfig.ADDR_W_RANGE],
                                 value=p.get("ADDR_W", 16), allow_blank=False, id="p-ADDR_W")
                    yield Label("Host baud")
                    yield CInput(str(p.get("BAUD", la.DEFAULT_BAUD)), id="p-BAUD",
                                type="integer")
                    yield Label("Bridge FIFO")
                    yield CSelect([(f"FIFO_AW {a}: {1 << a:,} bytes", a)
                                  for a in rtlconfig.FIFO_AW_RANGE],
                                 value=p.get("FIFO_AW", 11), allow_blank=False, id="p-FIFO_AW")
                    yield Label("Toolchain")
                    yield CSelect([("Vivado", "vivado"), ("nextpnr-xilinx", "nextpnr")],
                                 value=self.settings.get("toolchain", "vivado"),
                                 allow_blank=False, id="toolchain")
                yield Static(id="derived")
                with Horizontal(classes="buttons"):
                    yield Button("Save to top.sv", id="save-params", variant="primary")
                    yield Button("Revert", id="revert-params")
            with Vertical(classes="main"):
                with Horizontal(classes="buttons"):
                    yield Button("Lint", id="job-lint")
                    yield Button("Sim la_tb", id="job-sim-la")
                    yield Button("Sim bridge_tb", id="job-sim-bridge")
                    yield Button("Build", id="job-build", variant="primary")
                    yield Button("Program", id="job-program", variant="success")
                    yield Button("Build + program", id="job-build-program")
                    yield Button("Stop", id="job-stop", variant="error", disabled=True)
                yield RichLog(id="build-log", max_lines=5000, wrap=True)

    def compose_capture(self):
        c = self.settings.get("capture", {})
        with Horizontal():
            with Vertical(classes="side"):
                with Form():
                    yield Label("Rate")
                    yield CSelect([(r, r) for r in RATES], value=c.get("rate", "100M"),
                                 allow_blank=False, id="c-rate")
                    yield Label("Samples")
                    yield CInput(str(c.get("samples", 16384)), type="integer", id="c-samples")
                    yield Label("Channels")
                    opts, val = self.channel_options(c.get("channels", 8))
                    yield CSelect(opts, value=val, allow_blank=False, id="c-channels")
                    yield Label("Trigger")
                    yield CInput(c.get("trigger", ""), placeholder="e.g. 0=r,3=1", id="c-trigger")
                    yield Label("Pre-trigger %")
                    yield CInput(str(c.get("pre", 10)), type="integer", id="c-pre")
                    yield Label("Timeout s")
                    yield CInput(str(c.get("timeout", "")), placeholder="wait forever",
                                type="number", id="c-timeout")
                    yield Label("File name")
                    yield CInput(c.get("name", ""), placeholder="auto (timestamp)", id="c-name")
                    yield Label("Format")
                    yield CSelect([("VCD", "vcd"), ("CSV", "csv")], value=c.get("fmt", "vcd"),
                                 allow_blank=False, id="c-fmt")
                yield CCheckbox("Internal test pattern", c.get("test", False), id="c-test")
                yield CCheckbox("Open in viewer when done", c.get("open", False), id="c-open")
                with Horizontal(classes="buttons"):
                    yield Button("Capture", id="cap-run", variant="primary")
                    yield Button("Cancel", id="cap-cancel", variant="error", disabled=True)
                with Horizontal(classes="buttons"):
                    yield Button("Info", id="cap-info")
                    yield Button("Selftest", id="cap-selftest")
            with Vertical(classes="main"):
                with Horizontal(classes="buttons"):
                    yield CSelect([(v, v) for v in ("gtkwave", "surfer", "pulseview")
                                  if v in self.tools] or [("none found", "")],
                                 value=self.settings.get("viewer", "gtkwave")
                                 if self.settings.get("viewer", "gtkwave") in self.tools
                                 else Select.NULL, id="viewer", allow_blank=True,
                                 prompt="viewer")
                    yield Button("Open", id="cap-open", variant="primary")
                    yield Button("Refresh", id="cap-refresh")
                    yield Button("Decode", id="cap-decode")
                    yield CInput(c.get("decode", ""), placeholder="decode args, e.g. uart --rx 0",
                                id="decode-args")
                yield DataTable(id="cap-table", cursor_type="row", zebra_stripes=True)
                yield RichLog(id="cap-log", max_lines=2000, wrap=True)

    def compose_serial(self):
        sr = self.settings.get("serial", {})
        with Horizontal():
            with Vertical(classes="side"):
                with Form():
                    yield Label("Header")
                    yield CSelect([(h.upper(), h) for h in la.HEADERS],
                                 value=sr.get("header", "jc"), allow_blank=False, id="s-header")
                    yield Label("TX pin")
                    yield CSelect([(str(p), p) for p in PMOD_PINS], value=sr.get("tx", 2),
                                 allow_blank=False, id="s-tx")
                    yield Label("RX pin")
                    yield CSelect([(str(p), p) for p in PMOD_PINS], value=sr.get("rx", 3),
                                 allow_blank=False, id="s-rx")
                    yield Label("Baud")
                    yield CSelect([(str(b), b) for b in sorted(set(BAUDS) | {sr.get("baud", 115200)})],
                                  value=sr.get("baud", 115200),
                                 allow_blank=False, id="s-baud")
                    yield Label("Parity")
                    yield CSelect([("none", "N"), ("even", "E"), ("odd", "O")],
                                 value=sr.get("parity", "N"), allow_blank=False, id="s-parity")
                    yield Label("Stop bits")
                    yield CSelect([("1", 1), ("2", 2)], value=sr.get("stopbits", 1),
                                 allow_blank=False, id="s-stopbits")
                with Horizontal(classes="buttons"):
                    yield Button("Connect", id="ser-connect", variant="success")
                    yield Button("Pause", id="ser-pause")
                    yield Button("Detach", id="ser-detach", variant="error")
                with Horizontal(classes="buttons"):
                    yield Button("Detect baud", id="ser-detect",
                                 tooltip="measure the target's bit time on the RX pin")
                    yield Button("Clear log", id="ser-clear")
                yield CCheckbox("Hex view", sr.get("hex", False), id="s-hex")
                yield CCheckbox("Show what I send", sr.get("echo", True), id="s-echo")
                yield Static(id="ser-status")
            with Vertical(classes="main"):
                yield Log(id="ser-log", max_lines=20000)
                with Horizontal(id="ser-send-row"):
                    yield CInput(placeholder=r"text to send; \r \n \t \xNN escapes work",
                                id="ser-send")
                    yield CSelect([(k, k) for k in LINE_ENDINGS], value=sr.get("eol", "CRLF"),
                                 allow_blank=False, id="ser-eol")
                    yield Button("Send", id="ser-send-btn", variant="primary", compact=True)

    # ================================================================ start / stop
    def on_resize(self, event):
        self.check_size(event.size)

    def check_size(self, size):
        """Cover everything with a notice while the terminal is too small."""
        cover = self.query_one("#too-small", Static)
        small = size.width < MIN_WIDTH or size.height < MIN_HEIGHT
        if small:
            cover.update(f"[b]Terminal too small[/]\n\n"
                         f"needs {MIN_WIDTH} x {MIN_HEIGHT}, is {size.width} x {size.height}\n\n"
                         f"enlarge the window or zoom out (Ctrl+C twice quits)")
            if not cover.display:
                self.set_focus(None)            # keep keys away from hidden fields
        cover.display = small

    def on_mount(self):
        self.check_size(self.size)
        self.query_one("#cap-table", DataTable).add_columns("File", "Size", "Modified")
        self.refresh_channels()
        self.refresh_derived()
        self.refresh_captures()
        self.apply_port()
        self.set_interval(0.05, self.drain_rx)
        self.set_interval(2.0, self.refresh_status)
        missing = [t for t in ("vivado", "openFPGALoader") if t not in self.tools]
        log = self.query_one("#build-log", RichLog)
        log.write(Text(f"Project: {ROOT}", style="dim"))
        if missing:
            log.write(Text("Not found: " + ", ".join(missing), style="yellow"))

    def on_unmount(self):
        if self.cancel_evt is not None:         # a capture waiting for its trigger
            self.cancel_evt.set()
        self.save_settings()
        self.board.close()
        if self.job is not None and self.job.returncode is None:
            os.killpg(self.job.pid, signal.SIGTERM)

    def save_settings(self):
        q = self.query_one
        try:
            s = self.settings
            s["port"] = q("#port", Input).value
            s["tab"] = q(TabbedContent).active
            s["toolchain"] = q("#toolchain", Select).value
            v = q("#viewer", Select).value
            if v not in (Select.NULL, ""):
                s["viewer"] = v
            s["capture"] = {
                "rate": q("#c-rate", Select).value, "samples": self.int_of("#c-samples", 16384),
                "channels": q("#c-channels", Select).value, "trigger": q("#c-trigger").value,
                "pre": self.int_of("#c-pre", 10), "timeout": q("#c-timeout").value,
                "name": q("#c-name").value, "fmt": q("#c-fmt", Select).value,
                "test": q("#c-test", Checkbox).value, "open": q("#c-open", Checkbox).value,
                "decode": q("#decode-args").value,
            }
            s["serial"] = dict(self.serial_settings(), hex=q("#s-hex", Checkbox).value,
                               echo=q("#s-echo", Checkbox).value, eol=q("#ser-eol", Select).value)
            with open(SETTINGS, "w") as f:
                json.dump(s, f, indent=2)
        except Exception:                       # noqa: BLE001  never block quitting
            pass

    def int_of(self, sel, default):
        try:
            return int(self.query_one(sel, Input).value)
        except ValueError:
            return default

    def action_quit_twice(self):
        """Ctrl+C quits only when pressed twice within two seconds."""
        now = time.monotonic()
        if now - getattr(self, "_ctrl_c_at", -10.0) < 2.0:
            self.exit()
        else:
            self._ctrl_c_at = now
            self.notify("Press Ctrl+C again to quit", timeout=2)

    def action_tab(self, tab):
        # drop focus first: TabbedContent follows focus back to the old pane
        self.set_focus(None)
        self.query_one(TabbedContent).active = tab

    # ================================================================ status bar
    def board_params(self):
        """Parameters of the bitstream on the board, else of top.sv."""
        return self.settings.get("board_params") or self.params

    def link_baud(self):
        return int(self.board_params().get("BAUD") or la.DEFAULT_BAUD)

    def apply_port(self):
        self.board.configure(self.query_one("#port", Input).value.strip(), self.link_baud())
        self.board.fifo_bytes = 1 << int(self.board_params().get("FIFO_AW") or 11)
        self.refresh_status()

    @on(Input.Submitted, "#port")
    @on(Input.Blurred, "#port")
    def port_changed(self):
        self.apply_port()

    def refresh_status(self):
        b = self.board
        if b.bridge:
            mode = "[b green]bridge[/]"
        elif b.is_open():
            mode = "[b]SUMP[/]"
        else:
            mode = "[dim]closed[/]"
        bit = rtlconfig.bitstream_status()
        bit = {"current": "[green]current[/]", "stale": "[yellow]older than sources[/]",
               "missing": "[red]not built[/]"}[bit]
        exists = os.path.exists(b.path or "")
        port = "" if exists else "  [red](port not present)[/]"
        self.query_one("#status", Static).update(
            f"link {self.link_baud() / 1e6:g} Mbaud │ mode {mode} │ bitstream {bit}{port}")
        self.refresh_serial_status()

    # ================================================================ build tab
    def form_params(self):
        q = self.query_one
        p = dict(self.params)
        p["CHANNELS"] = q("#p-CHANNELS", Select).value
        p["ADDR_W"] = q("#p-ADDR_W", Select).value
        try:
            p["BAUD"] = int(q("#p-BAUD", Input).value)
        except ValueError:
            p["BAUD"] = 0
        p["FIFO_AW"] = q("#p-FIFO_AW", Select).value
        return p

    @on(Select.Changed, "#p-CHANNELS, #p-ADDR_W, #p-FIFO_AW")
    @on(Input.Changed, "#p-BAUD")
    def refresh_derived(self, _event=None):
        p = self.form_params()
        d = rtlconfig.Derived(p)
        dirty = any(p[k] != self.params.get(k) for k in rtlconfig.EDITABLE)
        both = f" ({d.depth_8ch:,} x 8 ch)" if p["CHANNELS"] == 16 else ""
        lines = [
            f"buffer   {d.depth:,} x {p['CHANNELS']} ch{both}",
            f"memory   {d.mem_bytes / 1024:g} KiB, ≈{d.bram:g} of {rtlconfig.BRAM_TILES} BRAM tiles",
            (f"link     {d.baud_actual / 1e6:.4g} Mbaud, {d.cpb} clk/bit, {d.baud_err:+.2%}"
             if d.cpb >= 8 else ""),
            (f"upload   {d.upload_s:.2f} s for a full buffer" if d.cpb >= 8 else ""),
        ]
        lines = [x for x in lines if x]
        lines += [f"[red]✗ {e}[/]" for e in d.errors]
        lines += [f"[yellow]! {w}[/]" for w in d.warnings]
        if dirty:
            lines.append("[yellow]unsaved changes[/]")
        self.query_one("#derived", Static).update("\n".join(lines))
        self.query_one("#save-params", Button).disabled = not dirty or bool(d.errors)

    @on(Button.Pressed, "#save-params")
    def save_params(self):
        p = self.form_params()
        changes = {k: p[k] for k in rtlconfig.EDITABLE if p[k] != self.params.get(k)}
        rtlconfig.write_params(changes)
        self.params = rtlconfig.read_params()
        log = self.query_one("#build-log", RichLog)
        log.write(Text("top.sv: " + ", ".join(f"{k}={v}" for k, v in changes.items()),
                       style="green"))
        self.refresh_derived()
        self.refresh_status()

    @on(Button.Pressed, "#revert-params")
    def revert_params(self):
        self.params = rtlconfig.read_params()
        p = self.params
        self.query_one("#p-CHANNELS", Select).value = p["CHANNELS"]
        self.query_one("#p-ADDR_W", Select).value = p["ADDR_W"]
        self.query_one("#p-BAUD", Input).value = str(p["BAUD"])
        self.query_one("#p-FIFO_AW", Select).value = p["FIFO_AW"]
        self.refresh_derived()

    def build_steps(self, which):
        sh = lambda name, *a: [os.path.join(SCRIPTS, name), *a]  # noqa: E731
        bit = sh("bitstream-vivado.sh") if self.query_one("#toolchain", Select).value == "vivado" \
            else sh("bitstream.sh")
        return {
            "lint": [("lint", sh("lint.sh"))],
            "sim-la": [("sim la_tb", sh("sim.sh", "la_tb"))],
            "sim-bridge": [("sim bridge_tb", sh("sim.sh", "bridge_tb"))],
            "build": [("build", bit)],
            "program": [("program", sh("program.sh"))],
            "build-program": [("build", bit), ("program", sh("program.sh"))],
        }[which]

    @on(Button.Pressed, "#job-lint, #job-sim-la, #job-sim-bridge, #job-build, "
                        "#job-program, #job-build-program")
    def start_job(self, event):
        which = event.button.id.removeprefix("job-")
        p = self.form_params()
        if any(p[k] != self.params.get(k) for k in rtlconfig.EDITABLE) and which != "program":
            self.notify("The Build tab has unsaved parameters; the run uses top.sv as saved.",
                        severity="warning")
        self.run_jobs(self.build_steps(which))

    @work(exclusive=True, group="build", exit_on_error=False)
    async def run_jobs(self, steps):
        log = self.query_one("#build-log", RichLog)
        self.set_job_buttons(True)
        try:
            for name, argv in steps:
                built = dict(self.params)
                log.write(Text(f"\n── {name}: {' '.join(os.path.relpath(a, ROOT) if a.startswith(ROOT) else a for a in argv)}",
                               style="bold cyan"))
                if name == "program" and rtlconfig.bitstream_status() == "stale":
                    log.write(Text("note: build/top.bit is older than the sources", style="yellow"))
                t0 = time.monotonic()
                proc = await asyncio.create_subprocess_exec(
                    *argv, cwd=ROOT, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, start_new_session=True)
                self.job = proc
                async for raw in proc.stdout:
                    log.write(style_line(raw.decode(errors="replace").rstrip()))
                rc = await proc.wait()
                dt = time.monotonic() - t0
                if rc != 0:
                    log.write(Text(f"✗ {name} failed (exit {rc}) after {dt:.0f} s", style="bold red"))
                    self.notify(f"{name} failed", severity="error")
                    return
                log.write(Text(f"✓ {name} done in {dt:.0f} s", style="bold green"))
                if name == "build":
                    self.settings["built_params"] = built
                    for line in self.vivado_summary():
                        log.write(Text(line, style="green"))
                if name == "program":
                    self.settings["board_params"] = self.settings.get("built_params") or built
                    self.board.forget()
                    self.apply_port()
                    self.refresh_channels()
                self.notify(f"{name} done")
        finally:
            self.job = None
            self.set_job_buttons(False)
            self.refresh_status()

    def vivado_summary(self):
        out = []
        build = os.path.join(ROOT, "build")
        try:
            with open(os.path.join(build, "vivado_timing.txt")) as f:
                lines = f.readlines()
            for i, line in enumerate(lines):
                if line.strip().startswith("WNS(ns)"):
                    vals = lines[i + 2].split()
                    out.append(f"timing: WNS {vals[0]} ns, TNS {vals[1]} ns")
                    break
            with open(os.path.join(build, "vivado_utilisation.txt")) as f:
                for line in f:
                    if line.startswith(("| Slice LUTs", "| Block RAM Tile")):
                        cells = [c.strip() for c in line.strip("|\n").split("|")]
                        out.append(f"{cells[0]}: {cells[1]} used ({cells[-1]}%)")
        except (OSError, IndexError):
            pass
        return out

    def set_job_buttons(self, running):
        for b in self.query("Button"):
            if b.id and b.id.startswith("job-"):
                b.disabled = running if b.id != "job-stop" else not running

    @on(Button.Pressed, "#job-stop")
    def stop_job(self):
        if self.job is not None and self.job.returncode is None:
            os.killpg(self.job.pid, signal.SIGTERM)
            self.query_one("#build-log", RichLog).write(Text("stopping…", style="yellow"))

    # ================================================================ capture tab
    def channel_options(self, want):
        n = int(self.board_params().get("CHANNELS") or 16)
        choices = [c for c in rtlconfig.CHANNEL_CHOICES if c <= n]
        return ([(f"{c} (ch0-{c - 1})", c) for c in choices],
                want if want in choices else choices[0])

    def refresh_channels(self):
        sel = self.query_one("#c-channels", Select)
        opts, val = self.channel_options(sel.value)
        sel.set_options(opts)
        sel.value = val

    def cap_log(self, msg, style=""):
        self.query_one("#cap-log", RichLog).write(Text(msg, style=style))

    def refresh_captures(self, select=None):
        table = self.query_one("#cap-table", DataTable)
        table.clear()
        os.makedirs(CAPTURES, exist_ok=True)
        files = []
        for d in (CAPTURES, ROOT):
            for name in os.listdir(d):
                if name.endswith((".vcd", ".csv")):
                    path = os.path.join(d, name)
                    files.append((os.path.getmtime(path), path))
        files.sort(reverse=True)
        for i, (mtime, path) in enumerate(files):
            table.add_row(os.path.relpath(path, ROOT), human_size(os.path.getsize(path)),
                          time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)), key=path)
            if path == select:
                table.move_cursor(row=i)

    def selected_capture(self):
        table = self.query_one("#cap-table", DataTable)
        if table.row_count == 0:
            return None
        key, _ = table.coordinate_to_cell_key(table.cursor_coordinate)
        return key.value

    def action_capture(self):
        self.start_capture()

    @on(Button.Pressed, "#cap-run")
    def start_capture(self):
        q = self.query_one
        try:
            rate = la.parse_rate(q("#c-rate", Select).value)
            samples = int(q("#c-samples", Input).value)
            pre = int(q("#c-pre", Input).value or 0)
            timeout = float(q("#c-timeout", Input).value) if q("#c-timeout", Input).value else None
            chans = q("#c-channels", Select).value
            trig = q("#c-trigger", Input).value.strip()
            la.parse_trigger(trig, int(self.board_params().get("CHANNELS") or 16))
            if not 0 <= pre <= 100:
                raise ValueError("pre-trigger must be 0-100 %")
        except ValueError as e:
            self.notify(f"capture settings: {e}", severity="error")
            return
        fmt = q("#c-fmt", Select).value
        name = q("#c-name", Input).value.strip() or time.strftime("cap-%Y%m%d-%H%M%S")
        if not name.endswith((".vcd", ".csv")):
            name += "." + fmt
        out = name if os.path.isabs(name) else os.path.join(CAPTURES, name)
        self.run_capture(dict(rate=rate, samples=samples, pre=pre, timeout=timeout,
                              chans=chans, trig=trig, out=out,
                              test=q("#c-test", Checkbox).value,
                              open=q("#c-open", Checkbox).value))

    def set_cap_busy(self, busy):
        for i in ("#cap-run", "#cap-info", "#cap-selftest"):
            self.query_one(i, Button).disabled = busy
        self.query_one("#cap-cancel", Button).disabled = not busy

    @work(thread=True, exclusive=True, group="board", exit_on_error=False)
    def run_capture(self, o):
        log = lambda m, s="": self.call_from_thread(self.cap_log, m, s)  # noqa: E731
        self.call_from_thread(self.set_cap_busy, True)
        self.cancel_evt = threading.Event()
        try:
            with self.board.sump(self.cancel_evt) as an:
                an.metadata()
                chans = min(o["chans"], an.channels)
                groups = sorted({c // 8 for c in range(chans)})
                trigger = la.parse_trigger(o["trig"], an.channels)
                log("armed, waiting for trigger…" if trigger[0] else "capturing…")
                samples, trig, rate = an.capture(o["rate"], o["samples"], o["pre"], trigger,
                                                 test_mode=o["test"], groups=groups,
                                                 timeout=o["timeout"])
            out = o["out"]
            os.makedirs(os.path.dirname(out), exist_ok=True)
            if out.endswith(".csv"):
                la.write_csv(out, samples, rate, chans)
            else:
                la.write_vcd(out, samples, rate, chans, trig)
            log(f"{len(samples)} samples × {chans} ch at {rate / 1e6:g} MHz → "
                f"{os.path.relpath(out, ROOT)}"
                + (f" (trigger at sample {trig})" if trig is not None else ""), "green")
            self.call_from_thread(self.refresh_captures, out)
            if o["open"] and out.endswith(".vcd"):
                self.call_from_thread(self.open_viewer, out)
        except la.Cancelled:
            log("capture cancelled", "yellow")
        except Exception as e:                  # noqa: BLE001
            log(f"capture failed: {e}", "red")
        finally:
            self.cancel_evt = None
            self.call_from_thread(self.set_cap_busy, False)
            self.call_from_thread(self.refresh_status)

    @on(Button.Pressed, "#cap-cancel")
    def cancel_capture(self):
        if self.cancel_evt is not None:
            self.cancel_evt.set()

    @on(Button.Pressed, "#cap-info")
    def board_info(self):
        self.run_board_cmd("info")

    @on(Button.Pressed, "#cap-selftest")
    def board_selftest(self):
        self.run_board_cmd("selftest")

    @work(thread=True, exclusive=True, group="board", exit_on_error=False)
    def run_board_cmd(self, which):
        log = lambda m, s="": self.call_from_thread(self.cap_log, m, s)  # noqa: E731
        self.call_from_thread(self.set_cap_busy, True)
        self.cancel_evt = threading.Event()
        try:
            with self.board.sump(self.cancel_evt) as an:
                if which == "info":
                    log("── info", "bold")
                    la.info(an, log)
                else:
                    log("── selftest (internal test pattern)", "bold")
                    ok = la.selftest(an, log)
                    log("selftest passed" if ok else "selftest FAILED", "green" if ok else "red")
        except la.Cancelled:
            log(f"{which} cancelled", "yellow")
        except Exception as e:                  # noqa: BLE001
            log(f"{which} failed: {e}", "red")
        finally:
            self.cancel_evt = None
            self.call_from_thread(self.set_cap_busy, False)
            self.call_from_thread(self.refresh_status)

    @on(Button.Pressed, "#cap-refresh")
    def _refresh(self):
        self.refresh_captures(self.selected_capture())

    @on(Button.Pressed, "#cap-open")
    def open_selected(self):
        path = self.selected_capture()
        if path:
            self.open_viewer(path)

    @on(DataTable.RowSelected, "#cap-table")
    def row_selected(self, event):
        self.open_viewer(event.row_key.value)

    def open_viewer(self, path):
        viewer = self.query_one("#viewer", Select).value
        if viewer in (Select.NULL, ""):
            self.notify("No wave viewer found (gtkwave, surfer or pulseview)", severity="error")
            return
        if not path.endswith(".vcd") and viewer != "pulseview":
            self.notify("Only VCD captures open in gtkwave/surfer", severity="warning")
            return
        os.makedirs(os.path.join(ROOT, "build"), exist_ok=True)
        logf = open(os.path.join(ROOT, "build", "viewer.log"), "ab")
        if path.endswith(".csv"):
            argv = ["pulseview", "-I", "csv", "-i", path]
        else:
            argv = [os.path.join(SCRIPTS, "view.sh"), f"--{viewer}", path]
        subprocess.Popen(argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=logf,
                         stderr=logf, start_new_session=True)
        logf.close()
        self.cap_log(f"opened {os.path.relpath(path, ROOT)} in {viewer}")

    @on(Button.Pressed, "#cap-decode")
    @on(Input.Submitted, "#decode-args")
    def run_decode(self):
        path = self.selected_capture()
        args = shlex.split(self.query_one("#decode-args", Input).value)
        if not path or not args:
            self.notify("Pick a capture and give decoder arguments, e.g. uart --rx 0",
                        severity="warning")
            return
        self.decode_worker([sys.executable, os.path.join(HOST, "decode.py"), args[0], path,
                            *args[1:]])

    @work(exclusive=True, group="decode", exit_on_error=False)
    async def decode_worker(self, argv):
        self.cap_log("── decode " + " ".join(shlex.quote(a) for a in argv[2:]), "bold")
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        for line in out.decode(errors="replace").splitlines():
            self.cap_log(line, "red" if proc.returncode else "")

    # ================================================================ serial tab
    def serial_settings(self):
        q = self.query_one
        return {"header": q("#s-header", Select).value, "tx": q("#s-tx", Select).value,
                "rx": q("#s-rx", Select).value, "baud": q("#s-baud", Select).value,
                "parity": q("#s-parity", Select).value, "stopbits": q("#s-stopbits", Select).value}

    def refresh_serial_status(self):
        b = self.board
        a = b.attached
        if a:
            where = (f"{a['header'].upper()} TX pin {a['tx']} / RX pin {a['rx']}, "
                     f"{a['baud']} 8{a['parity']}{a['stopbits']}")
            state = ("[b green]live[/]" if b.bridge else
                     "[yellow]paused[/] (the board buffers what the target sends)")
        else:
            where, state = "not attached", "[dim]idle[/]"
        self.query_one("#ser-status", Static).update(
            f"{state}\n{where}\nreceived {self.rx_count:,} bytes")
        self.query_one("#ser-pause", Button).disabled = not b.bridge
        self.query_one("#ser-detach", Button).disabled = a is None
        self.query_one("#ser-connect", Button).label = "Resume" if a and not b.bridge \
            and a == self.serial_settings() else "Connect"

    @on(Select.Changed, "#s-header, #s-tx, #s-rx, #s-baud, #s-parity, #s-stopbits")
    def _serial_form_changed(self):
        self.refresh_serial_status()

    @on(Button.Pressed, "#ser-connect")
    def serial_connect(self):
        s = self.serial_settings()
        if s["tx"] == s["rx"]:
            self.notify("TX and RX must be different pins", severity="error")
            return
        if s["header"] in ("ja", "jb"):
            self.notify("JA/JB are analyser inputs: the bridge's TX pin will drive that channel",
                        severity="warning")
        a = self.board.attached
        self.serial_op("resume" if a == s and not self.board.bridge else "connect", s)

    @on(Button.Pressed, "#ser-detect")
    def serial_detect(self):
        s = self.serial_settings()
        self.rxq.put(("event", f"measuring the baud rate on {s['header'].upper()} "
                               f"pin {s['rx']}… (send some text from the target)"))
        self.detect_worker(s["header"], s["rx"])

    @work(thread=True, exclusive=True, group="board", exit_on_error=False)
    def detect_worker(self, header, rx):
        event = lambda t: self.rxq.put(("event", t))  # noqa: E731
        btn = self.query_one("#ser-detect", Button)
        self.call_from_thread(setattr, btn, "disabled", True)
        self.cancel_evt = threading.Event()
        try:
            with self.board.sump(self.cancel_evt) as an:
                m = an.measure_baud(header, rx, 3.0)
            if m is None:
                event("no traffic on the RX pin: nothing to measure")
            else:
                event(f"measured {m['raw']:.0f} baud (bit = {m['clocks']} clocks, "
                      f"{m['edges']} edges) -> {m['baud']}")
                self.call_from_thread(self.set_serial_baud, m["baud"])
        except la.Cancelled:
            pass
        except Exception as e:                  # noqa: BLE001
            event(f"baud detection failed: {e}")
        finally:
            self.cancel_evt = None
            self.call_from_thread(setattr, btn, "disabled", False)
            self.call_from_thread(self.refresh_status)

    def set_serial_baud(self, baud):
        sel = self.query_one("#s-baud", Select)
        if baud not in BAUDS:
            sel.set_options([(str(b), b) for b in sorted(set(BAUDS) | {baud})])
        sel.value = baud

    @on(Button.Pressed, "#ser-pause")
    def serial_pause(self):
        self.serial_op("pause")

    @on(Button.Pressed, "#ser-detach")
    def serial_detach(self):
        self.serial_op("detach")

    @work(thread=True, exclusive=True, group="board", exit_on_error=False)
    def serial_op(self, op, s=None):
        event = lambda t: self.rxq.put(("event", t))  # noqa: E731
        try:
            if op == "connect":
                actual = self.board.enter_bridge(s)
                err = actual / s["baud"] - 1
                event(f"connected: {s['header'].upper()} TX {s['tx']} RX {s['rx']}, "
                      f"{actual:.0f} baud ({err:+.2%})")
                if s["baud"] / 10 > self.link_baud() / 10:
                    event("warning: the target is faster than the USB link")
            elif op == "resume":
                self.board.resume_bridge()
                event("resumed")
            elif op == "pause":
                self.board.leave_bridge()
                event("paused: link back in SUMP mode, port still attached")
            else:
                self.board.detach()
                event("detached: header pins released")
        except Exception as e:                  # noqa: BLE001
            event(f"{op} failed: {e}")
        self.call_from_thread(self.refresh_status)

    @on(Input.Submitted, "#ser-send")
    @on(Button.Pressed, "#ser-send-btn")
    def serial_send(self):
        inp = self.query_one("#ser-send", Input)
        data = parse_escapes(inp.value) + LINE_ENDINGS[self.query_one("#ser-eol", Select).value]
        if not data:
            return
        try:
            self.board.send(data)
        except RuntimeError as e:
            self.notify(str(e), severity="warning")
            return
        if self.query_one("#s-echo", Checkbox).value:
            log = self.query_one("#ser-log", Log)
            text = inp.value
            log.write(("" if not log.lines or log.lines[-1] == "" else "\n") + f"» {text}\n")
        inp.value = ""

    @on(Button.Pressed, "#ser-clear")
    def serial_clear(self):
        self.query_one("#ser-log", Log).clear()
        self.rx_count = 0
        self.hex_offset = 0
        self.refresh_serial_status()

    @on(Checkbox.Changed, "#s-hex")
    def _hex_changed(self):
        self.decoder = TextDecoder()
        self.hex_offset = 0

    def drain_rx(self):
        if self.rxq.empty():
            return
        data = bytearray()
        events = []
        while True:
            try:
                item = self.rxq.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, tuple):
                events.append(item[1])
            else:
                data += item
        log = self.query_one("#ser-log", Log)
        if data:
            self.rx_count += len(data)
            if self.query_one("#s-hex", Checkbox).value:
                for line in hexdump(bytes(data), self.hex_offset):
                    log.write_line(line)
                self.hex_offset += len(data)
            else:
                log.write(self.decoder.feed(bytes(data)))
        for e in events:
            nl = "" if not log.lines or log.lines[-1] == "" else "\n"
            log.write(f"{nl}── {e}\n")
        if events:
            self.refresh_status()
        else:
            self.refresh_serial_status()


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Terminal UI for the Basys 3 debug machine")
    ap.add_argument("--port", help=f"USB-UART device (default {la.DEFAULT_PORT}, or the last used)")
    args = ap.parse_args(argv)
    DebugApp(port=args.port).run()
