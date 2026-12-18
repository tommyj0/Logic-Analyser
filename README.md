# Logic Analyser

## Overview

A debug machine for the Xilinx Basys 3 (`xc7a35tcpg236-1`): a 16-channel
logic analyser plus a **USB-to-serial adapter** on a Pmod header of your
choice (see [Serial bridge](#serial-bridge)). The analyser
samples at up to **100 MHz** (the board's oscillator) into a 64K-sample
block-RAM buffer (128K samples when only 8 channels are used) with a
configurable pre-trigger window. The board talks to
the host over the **micro-USB** port: the FT2232's second channel is a USB-UART,
which shows up as `/dev/ttyUSB1` on Linux.

The USB-UART tops out at a few MB/s, so the analyser cannot stream 100 MHz
data live. It captures into on-chip memory, then uploads. The link runs at
**4 Mbaud** (exactly 25 clocks per bit), so a full 64K × 16-channel buffer
uploads in about 0.35 s.

It speaks the **SUMP / OpenBench Logic Sniffer** protocol, so it works with
sigrok-cli and PulseView (`ols` driver) as well as the bundled Python tool.

| Board I/O   | Use                                                       |
|-------------|-----------------------------------------------------------|
| Pmod JA     | channels 0-7                                              |
| Pmod JB     | channels 8-15                                             |
| Pmod JC     | demo output: counter, 12.5 MHz on JC0 down to 97.7 kHz on JC7; default serial-bridge header |
| Pmod JXADC  | serial bridge (optional)                                  |
| micro-USB   | power, JTAG programming and the host UART                 |
| btnC        | reset                                                     |
| LD0-LD3     | armed, triggered, uploading, host activity                |
| LD8-LD15    | live level of channels 0-7                                |

Inputs are LVCMOS33. **Do not connect 5 V signals directly.**

### Status LEDs

| LED       | Meaning                                                                 |
|-----------|-------------------------------------------------------------------------|
| LD0       | **Armed:** capturing and waiting for the trigger (or for the pre-trigger history to fill) |
| LD1       | **Triggered:** recording the post-trigger samples                       |
| LD2       | **Uploading:** sending the capture to the host                          |
| LD3       | **Host activity:** lit for about 80 ms after each byte received from the PC |
| LD4       | **Serial attached:** the bridge is driving its TX pin                   |
| LD5       | **Bridge mode:** the USB link is a serial pipe, not SUMP                |
| LD6       | **Serial activity:** a byte sent or received on the target port         |
| LD7       | **Serial error:** framing or parity error, or a buffer overflowed       |
| LD8-LD15  | live level of channels 0-7 (JA pins), sampled continuously             |

A normal capture lights LD0, then LD1, then LD2, then all three go out. LD0
staying on means the trigger condition hasn't happened yet. At 100 MHz with no
trigger, the capture is too quick to see and you'll mostly notice LD2 and LD3.
A fast-toggling input on LD8-LD15 shows as a dim glow.

## Requirements

- [OSS CAD Suite](https://github.com/YosysHQ/oss-cad-suite-build). The scripts
  find `ext/oss-cad-suite`, `$OSS_CAD_SUITE`, or the sibling
  `../RV32-CPU/ext/oss-cad-suite` installation.
- Python 3.8+ with `pyserial` (`pip install -r host/requirements.txt`).
- For bitstreams, either nextpnr-xilinx and Project X-Ray, or Vivado
  (`scripts/bitstream-vivado.sh`).

## Quick Start

```sh
./scripts/check-tools.sh
./scripts/sim.sh la_tb          # self-checking system test (prints PASS)
./scripts/sim.sh bridge_tb      # serial bridge test (prints PASS)
./scripts/lint.sh               # Verilator lint
./scripts/synth.sh              # Yosys synthesis -> build/top.json
./scripts/bitstream.sh          # nextpnr-xilinx + Project X-Ray -> build/top.bit
./scripts/bitstream-vivado.sh   # or: Vivado batch flow -> build/top.bit
./scripts/program.sh            # configure the Basys 3 over JTAG
```

### Terminal UI

```sh
pip install -r host/requirements.txt   # pyserial and textual
./host/tui.py                          # or: ./host/tui.py --port /dev/ttyUSB1
```

One screen for the whole loop, with three tabs (F1-F3). Press Ctrl+C twice
to quit:

- **Build:** set `CHANNELS`, `ADDR_W` (buffer depth), the host link `BAUD`
  and the bridge `FIFO_AW`. It shows the buffer size, a block-RAM estimate
  and the link's baud error as you change them. **Save to top.sv** rewrites
  those parameter defaults in `rtl/top.sv`, so every flow picks them up.
  Lint, both simulations, Vivado or nextpnr builds and programming run from
  buttons, with their output in the log. After programming, the other tabs
  use the programmed build's link rate and channel count.
- **Capture:** the `la.py capture` options as a form, plus Info and
  Selftest. Captures go to `captures/` (Ctrl-R captures from any tab), and
  Cancel aborts a capture that is still waiting for its trigger. The list
  opens a capture in gtkwave, surfer or PulseView (Enter or Open), and runs
  `decode.py` on it with the arguments you type, e.g. `uart --rx 0`.
- **Serial:** pick the header, pins, baud and framing, then Connect. What
  the target sends appears live (text or hex), and the line at the bottom
  sends text with a chosen line ending (`\r`, `\n`, `\xNN` escapes
  work). Pause returns the link to SUMP mode with the port still attached,
  and Detach releases the pins. A capture while the bridge is live pauses
  it, captures, and resumes it. The board buffers what the target sends in
  the meantime. **Detect baud** measures the target's rate on the RX pin (as
`la.py serial -b auto` does) and sets the Baud field.

The TUI needs a terminal of at least 110 × 36 characters, and covers itself
with a notice while the window is smaller. Settings are kept in `.la-tui.json` (not tracked).

### Capturing

```sh
./host/la.py info                                    # ID and metadata
./host/la.py selftest                                # check the internal test pattern
./host/la.py capture -r 100M -n 65536 -o cap.vcd     # capture immediately
./host/la.py capture -r 10M -n 20000 --pre 25 -t 0=f,1=1 -o cap.vcd
./scripts/view.sh cap.vcd                            # open in gtkwave, all channels added
./scripts/view.sh --surfer cap.vcd                   # or surfer / --pulseview
```

Trigger terms are `CHANNEL=COND`, where COND is `0`, `1`, `r` (rising) or
`f` (falling). All terms must hold at once. The trigger waits until the
pre-trigger part of the buffer has filled. For a loop-back test, jumper JC to
JA.

With sigrok:

```sh
sigrok-cli -d ols:conn=/dev/ttyUSB1:serialcomm=4000000/8n1 \
    --config samplerate=10M --samples 10000 -t 0=r -o cap.sr
```

In PulseView, choose *Openbench Logic Sniffer & SUMP compatibles*, interface
Serial Port, `/dev/ttyUSB1`, baud rate 4000000.

## Serial bridge

The board has one USB-UART, so the bridge and the analyser take turns on it.
After reset the link speaks SUMP as before. `la.py serial` attaches the target
port to a header and switches the link to a transparent pipe:

```sh
./host/la.py serial -b 115200                       # JC: TX on pin 2, RX on pin 3
./host/la.py serial --header jxadc --tx 1 --rx 7 -b 9600 --parity E --stopbits 2
```

Don't know the target's rate? `la.py serial -b auto` listens on the RX pin
first (2 s by default, `--detect-time`) and picks the rate for you, and
`la.py baud --header jc --rx 3` only measures it. The board times the
shortest gap between two edges on the pin, which is one bit as soon as the
traffic has a lone 0 or 1 bit, and the host snaps the result to the nearest
standard rate within 4%. Traffic with no single-bit pulse (rare, but 0x00 /
0xFF only would do it) reads as a multiple of the bit time, so send some
`U` (0x55) if the guess looks wrong.

Press **Ctrl-]** to leave. That sends a UART break, which puts the board back
in SUMP mode. The port stays attached, and up to 2 KB of target output is
buffered while you capture. Run `la.py serial` again to see it. `la.py
serial --detach` releases the pins. btnC also releases them.

To use your own terminal, run `la.py serial --no-term ...` and open the
USB port at the link rate, not the target's: `picocom -b 4000000
/dev/ttyUSB1`. Send a break to get back to SUMP mode (picocom: `C-a C-\`), or
run `la.py serial --exit`. Every `la.py` command starts with a break, so
`la.py` always works. PulseView does not send a break. Leave bridge mode
before you use PulseView.

- **Pins:** any header (JA, JB, JC, JXADC) and any two signal pins, given as
  Pmod pin numbers 1-4 and 7-10. TX idles high and is the only pin driven.
  Wire TX to the target's RX and RX to its TX, plus ground. While the bridge
  uses JC, the demo counter is switched off. On JA or JB the analyser still
  records both lines, so you can capture and decode your own serial traffic.
  JC and JXADC have pull-ups, so an unconnected RX reads idle. JA and JB have
  none, to leave the probes unloaded.
- **Framing:** 8 data bits, parity none/even/odd, 1 or 2 stop bits, 96 baud
  to 12.5 Mbaud (`CLK_HZ / baud` clocks per bit, rounded). Above about 3.6
  Mbaud the target can outrun the 4 Mbaud USB link.
- **Flow control:** none. Host-to-target bytes go through a 2 KB buffer.
  `la.py` paces pasted text to the target's rate. Other terminals can
  overflow it on long pastes at low baud rates, and LD7 lights when that
  happens. Bytes with a parity error are still delivered, and LD7 flashes.
  Bytes with a framing error are dropped.
- **Captures while bridged:** a capture armed before entering bridge mode
  keeps running. Its upload waits until the link is back in SUMP mode.

## Structure

```
constr/   Basys 3 pin and timing constraints
rtl/      top.sv (board, pads), debug_core.sv (host UART, SUMP/bridge mode,
          serial port), la_core.sv (analyser + responder), sump_cmd.sv
          (decoder), capture.sv (divider/trigger/ring buffer/readout),
          sample_ram.sv, ser_tx.sv/ser_rx.sv (configurable target UART),
          baud_meter.sv (auto-baud),
          fifo.sv, uart_rx.sv, uart_tx.sv, sync.sv, headers/sump.vh
sim/      la_tb.sv: drives the UART like a host and checks the results
          bridge_tb.sv: serial bridge against a model target UART
scripts/  OSS CAD Suite flow (same layout as RV32-CPU) + Vivado fallback
host/     la.py: capture to VCD/CSV, info, selftest, serial bridge terminal
          tui.py + latui/: terminal UI; decode.py: SPI/I2C/UART decoder
```

## Protocol notes

Standard SUMP commands supported: reset `00`, run `01`, ID `02` (`1ALS`),
metadata `04`, divider `80`, read/delay count `81` (and the 32-bit forms `83`
and `84`), flags `82`, and stage-0 trigger mask/value/config `C0`/`C1`/`C2`.
Long commands send their 4 data bytes LSB first. Samples are returned newest
first, one byte per enabled 8-channel group.

Implemented flags: channel-group disable (bits 5:2) and internal test pattern
(bit 11), which replaces the probes with a 100 MHz counter.

Extension: `C3` sets an **edge mask**. Masked channels that are also in it
must have changed into their trigger level. A reset (`00`) clears it, so
standard clients are unaffected.

Extension: `B2` starts auto-baud on one header pin (header and RX fields as
in `B0`), and `B3` replies with 4 bytes, LSB first: the shortest time
between two edges in clocks (bits 19:0, all ones if fewer than two edges)
and the number of edges seen (bits 31:20). Both work with or without an
attached port.

Extension: `B0` attaches the serial port, and `B1` enters bridge mode. The
field layout of `B0` is in `rtl/headers/sump.vh`. A UART break of 1 ms or
longer always returns to SUMP mode and drops any half-sent command. A SUMP
reset leaves the serial port attached.

Limits: one trigger stage; no RLE, demux, noise filter or external clock.

Capture depth depends on how many 8-channel groups are enabled. With both
groups (16 channels) it is 65536 samples. With one group (channels 0-7 or
8-15) two samples are packed into each RAM word, so it is 131072 samples. The
metadata reports 128 KiB of sample memory, so sigrok works out the right
limit for either case. `host/la.py` records channels 0-7 by default; pass
`--channels 16` for all 16.

Build parameters live at the top of `rtl/top.sv` (the TUI's Build tab
edits them for you):

| Parameter   | Default | Meaning                                                    |
|-------------|---------|------------------------------------------------------------|
| `CHANNELS`  | 16      | 8, 16, 24 or 32 channels: JA, then JB, JC, JXADC           |
| `ADDR_W`    | 16      | buffer depth is 2^ADDR_W samples (twice that when one 8-channel group of a 16-channel build is used) |
| `BAUD`      | 4000000 | host link rate; pass `--baud` to `la.py` to match          |
| `FIFO_AW`   | 11      | serial bridge buffers, 2^FIFO_AW bytes each way            |

The sample buffer needs `CHANNELS * 2^ADDR_W` bits of block RAM, and the
XC7A35T has 50 36 Kb tiles, so 16 × 64K is about the limit (8 × 128K and
32 × 32K fit too). With 24 or 32 channels the JC demo counter is recorded
on channels 16-23.
