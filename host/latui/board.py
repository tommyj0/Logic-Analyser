"""The board's one USB-UART, shared by the analyser and the serial bridge.

The link is either in SUMP mode (captures, info) or in bridge mode (a
transparent pipe to the target serial port).  Board keeps track of which, and
`sump()` pauses the bridge around an analyser transaction: a break returns the
board to SUMP mode (the target port stays attached and buffers what the target
sends), and afterwards SERIAL_ENTER puts it back into bridge mode.
"""

import codecs
import contextlib
import queue
import threading
import time

import la


class Board:
    def __init__(self, on_rx=None, on_event=None):
        self.path = None
        self.link_baud = la.DEFAULT_BAUD
        self.port = None
        self.lock = threading.RLock()       # one transaction on the link at a time
        self.on_rx = on_rx or (lambda data: None)
        self.on_event = on_event or (lambda text: None)
        self.attached = None                # dict of the target port settings
        self.bridge = False                 # link is a serial pipe right now
        self.fifo_bytes = la.SERIAL_FIFO
        self._rx_stop = threading.Event()
        self._rx_thread = None
        self._txq = queue.Queue()
        self._tx_thread = threading.Thread(target=self._tx_loop, daemon=True)
        self._tx_thread.start()
        self.analyser = None

    # ------------------------------------------------------------ port
    def configure(self, path, link_baud):
        """Change port or link rate; reopens on next use if either changed."""
        if (path, link_baud) != (self.path, self.link_baud):
            self.close()
            self.path, self.link_baud = path, link_baud

    def is_open(self):
        return self.port is not None

    def _open(self):
        if self.port is None:
            import serial
            self.port = serial.Serial(self.path, self.link_baud, timeout=0.1)
            self.analyser = la.Analyser(self.port)
            self.analyser.resync()
            self.bridge = False
        return self.analyser

    def close(self):
        self._stop_reader()
        with self.lock:
            if self.port is not None:
                with contextlib.suppress(Exception):
                    if self.bridge:
                        self.analyser.resync()
                    self.port.close()
            self.port = self.analyser = None
            self.bridge = False

    def forget(self):
        """The board was reset (e.g. reprogrammed): no bridge, nothing attached."""
        self._stop_reader()
        with self.lock:
            self.bridge = False
            self.attached = None
            if self.port is not None:
                with contextlib.suppress(Exception):
                    self.port.reset_input_buffer()

    # ------------------------------------------------------------ analyser
    @contextlib.contextmanager
    def sump(self, cancel=None):
        """Yield an la.Analyser with the link in SUMP mode; restore the bridge after."""
        with self.lock:
            resume = self.bridge
            try:
                if resume:
                    self._stop_reader()
                    self.on_event("bridge paused for the analyser")
                an = self._open()
                an.resync()
                self.bridge = False
                an.cancel = cancel
                yield an
            except (la.Cancelled, TimeoutError):
                with contextlib.suppress(Exception):
                    self.analyser.reset()       # SUMP reset aborts the armed capture
                raise
            except OSError:                     # includes SerialException: unplugged?
                resume = False
                self.close()
                raise
            finally:
                if self.analyser is not None:
                    self.analyser.cancel = None
                if resume and self.port is not None:
                    with contextlib.suppress(Exception):
                        self.port.write(la.long_cmd(la.SERIAL_ENTER, 0))
                        self.port.flush()
                        self.bridge = True
                        self._start_reader()
                        self.on_event("bridge resumed")

    # ------------------------------------------------------------ bridge
    def enter_bridge(self, settings):
        """settings: dict(baud, header, tx, rx, parity, stopbits)."""
        word = la.serial_cfg_word(settings["baud"], settings["header"], settings["tx"],
                                  settings["rx"], settings["parity"], settings["stopbits"])
        with self.lock:
            self._stop_reader()
            an = self._open()
            an.resync()
            an.serial_attach(word, enter=True)
            self.attached = dict(settings)
            self.bridge = True
            self._start_reader()
        return la.CLK_HZ / (word & 0xFFFFF)

    def resume_bridge(self):
        """Back into bridge mode with the port as already attached."""
        if self.attached is None:
            raise RuntimeError("no serial port attached")
        with self.lock:
            self._stop_reader()
            an = self._open()
            an.resync()
            self.port.write(la.long_cmd(la.SERIAL_ENTER, 0))
            self.port.flush()
            self.bridge = True
            self._start_reader()

    def leave_bridge(self):
        """Back to SUMP mode; the target port stays attached and buffers."""
        with self.lock:
            self._stop_reader()
            if self.port is not None:
                self.analyser.resync()
            self.bridge = False

    def detach(self):
        with self.lock:
            self._stop_reader()
            an = self._open()
            an.resync()
            an.serial_attach(la.serial_cfg_word(115200, enable=False), enter=False)
            self.bridge = False
            self.attached = None

    def send(self, data):
        """Queue bytes for the target; paced so the FPGA buffer never overflows."""
        if not self.bridge:
            raise RuntimeError("the bridge is not connected")
        self._txq.put(bytes(data))

    def _tx_loop(self):
        sent, start = 0, time.monotonic()
        while True:
            data = self._txq.get()
            for i in range(0, len(data), 64):
                chunk = data[i:i + 64]
                s = self.attached or {"baud": 115200, "parity": "N", "stopbits": 1}
                frame = 10 + (s["parity"] != "N") + (s["stopbits"] == 2)
                rate = s["baud"] / frame
                budget = self.fifo_bytes // 2
                backlog = sent - (time.monotonic() - start) * rate
                if backlog < 0:
                    sent, start, backlog = 0, time.monotonic(), 0
                if backlog + len(chunk) > budget:
                    time.sleep((backlog + len(chunk) - budget) / rate)
                with self.lock:
                    if not self.bridge or self.port is None:
                        self.on_event(f"dropped {len(data) - i} bytes: bridge not connected")
                        break
                    try:
                        self.port.write(chunk)
                    except Exception as e:      # noqa: BLE001
                        self.on_event(f"write failed: {e}")
                        break
                sent += len(chunk)

    def _start_reader(self):
        self._rx_stop.clear()
        port, stop = self.port, self._rx_stop

        def run():
            while not stop.is_set():
                try:
                    data = port.read(4096)
                except Exception as e:          # noqa: BLE001
                    if not stop.is_set():
                        self.on_event(f"read failed: {e}")
                    return
                if data and not stop.is_set():
                    self.on_rx(data)

        self._rx_thread = threading.Thread(target=run, daemon=True)
        self._rx_thread.start()

    def _stop_reader(self):
        if self._rx_thread is not None:
            self._rx_stop.set()
            self._rx_thread.join(1.0)
            self._rx_thread = None


class TextDecoder:
    """Bytes from the target -> printable text, across read boundaries."""

    def __init__(self):
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self._cr = False

    def feed(self, data):
        text = self._dec.decode(data)
        out = []
        for c in text:
            if c == "\r":
                out.append("\n")
                self._cr = True
                continue
            if c == "\n" and self._cr:          # CRLF -> one newline
                self._cr = False
                continue
            self._cr = False
            if c == "\n" or c == "\t" or c >= " ":
                out.append(c)
            elif c != "\x00":
                out.append(f"\\x{ord(c):02x}")
        return "".join(out)


def hexdump(data, offset=0):
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{offset + i:08x}  {hexs:<47}  {text}")
    return lines


def parse_escapes(text):
    """'AT\\r\\n' style escapes (\\n \\r \\t \\\\ \\xNN) -> bytes."""
    out = bytearray()
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            n = text[i + 1]
            simple = {"n": 10, "r": 13, "t": 9, "\\": 92, "0": 0, "e": 27}
            if n in simple:
                out.append(simple[n])
                i += 2
                continue
            if n == "x" and len(text) >= i + 4:
                try:
                    out.append(int(text[i + 2:i + 4], 16))
                    i += 4
                    continue
                except ValueError:
                    pass
        out += c.encode()
        i += 1
    return bytes(out)
