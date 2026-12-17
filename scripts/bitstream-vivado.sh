#!/usr/bin/env bash
# Fallback bitstream flow using Vivado in batch mode (for when nextpnr-xilinx /
# Project X-Ray are not installed).  Set VIVADO to the vivado binary if it is
# not on PATH.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/oss-cad-common.sh"
prepare_build_dirs

vivado="${VIVADO:-$(command -v vivado || true)}"
if [[ -z "$vivado" ]]; then
    vivado="$(ls /tools/Xilinx/Vivado/*/bin/vivado /opt/Xilinx/Vivado/*/bin/vivado 2>/dev/null | sort -V | tail -n1 || true)"
fi
[[ -x "$vivado" ]] || { echo "error: vivado not found; set VIVADO=/path/to/vivado" >&2; exit 127; }

(cd "$BUILD_DIR" && "$vivado" -mode batch -nojournal -log vivado.log \
    -source "$SCRIPT_DIR/vivado.tcl" -tclargs "$ROOT_DIR" "$BUILD_DIR")
echo "Bitstream written to $BUILD_DIR/top.bit"
