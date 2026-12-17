#!/usr/bin/env bash
# Synthesize the Basys 3 design to a nextpnr-xilinx JSON netlist.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/oss-cad-common.sh"
need_tool yosys
prepare_build_dirs
mapfile -t sources < <(rtl_sources)

read_cmd="read_verilog -sv -I$HEADER_DIR"
for source in "${sources[@]}"; do read_cmd+=" $source"; done

yosys -l "$BUILD_DIR/synth.log" -p "$read_cmd; synth_xilinx -family xc7 -top top; \
    tee -o $BUILD_DIR/utilisation.txt stat; write_json $BUILD_DIR/top.json"
