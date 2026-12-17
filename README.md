# Logic Analyser

## Overview

A 16-channel logic analyser for the Xilinx Basys 3 (`xc7a35tcpg236-1`). It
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
| Pmod JC     | demo output: counter, 12.5 MHz on JC0 down to 97.7 kHz on JC7 |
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
| LD4-LD7   | unused (off)                                                            |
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
./scripts/lint.sh               # Verilator lint
./scripts/synth.sh              # Yosys synthesis -> build/top.json
./scripts/bitstream.sh          # nextpnr-xilinx + Project X-Ray -> build/top.bit
./scripts/bitstream-vivado.sh   # or: Vivado batch flow -> build/top.bit
./scripts/program.sh            # configure the Basys 3 over JTAG
```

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

## Structure

```
constr/   Basys 3 pin and timing constraints
rtl/      top.sv (board), la_core.sv (UART + responder), sump_cmd.sv (decoder),
          capture.sv (divider/trigger/ring buffer/readout), sample_ram.sv,
          uart_rx.sv, uart_tx.sv, sync.sv, headers/sump.vh
sim/      la_tb.sv: drives the UART like a host and checks the results
scripts/  OSS CAD Suite flow (same layout as RV32-CPU) + Vivado fallback
host/     la.py: capture to VCD/CSV, info, selftest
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

Limits: one trigger stage; no RLE, demux, noise filter or external clock.

Capture depth depends on how many 8-channel groups are enabled. With both
groups (16 channels) it is 65536 samples. With one group (channels 0-7 or
8-15) two samples are packed into each RAM word, so it is 131072 samples. The
metadata reports 128 KiB of sample memory, so sigrok works out the right
limit for either case. `host/la.py` records channels 0-7 by default; pass
`--channels 16` for all 16.

Change `ADDR_W` or `BAUD` in `rtl/top.sv`, and pass `--baud` to the host
tool to match.
