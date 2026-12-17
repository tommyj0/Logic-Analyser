#!/usr/bin/env bash
# Compile and run a SystemVerilog testbench with Icarus Verilog.
# Usage: ./scripts/sim.sh [--wave] [la_tb|uart_tb|...] [optional vvp arguments]

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/oss-cad-common.sh"

tb=""
wave=0
vvp_args=()

while (($#)); do
    case "$1" in
        --wave)
            wave=1
            ;;
        --help|-h)
            echo "Usage: $0 [--wave] [la_tb|uart_tb|...] [optional vvp arguments]"
            exit 0
            ;;
        *)
            if [[ -z "$tb" ]]; then
                tb="$1"
            else
                vvp_args+=("$1")
            fi
            ;;
    esac
    shift
done

tb="${tb:-la_tb}"
tb_file="$ROOT_DIR/sim/$tb.sv"
[[ -f "$tb_file" ]] || { echo "error: testbench not found: $tb_file" >&2; exit 2; }
need_tool iverilog
need_tool vvp
if ((wave)); then
    need_tool gtkwave
fi
prepare_build_dirs

mapfile -t sources < <(rtl_sources)
output="$BUILD_DIR/${tb}.vvp"
iverilog -g2012 -Wall -s "$tb" -I "$HEADER_DIR" -o "$output" "${sources[@]}" "$tb_file"
(cd "$BUILD_DIR" && vvp -n "$output" "${vvp_args[@]}")

if ((wave)); then
    vcd_file="$BUILD_DIR/${tb}.vcd"
    wave_config="$ROOT_DIR/sim/${tb}.gtkw"
    [[ -s "$vcd_file" ]] || { echo "error: simulation did not produce $vcd_file" >&2; exit 1; }
    if [[ -f "$wave_config" ]]; then
        exec gtkwave "$vcd_file" "$wave_config"
    fi
    exec gtkwave "$vcd_file"
fi
