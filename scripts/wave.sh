#!/usr/bin/env bash
# Run the top-level testbench and open its waveform.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$SCRIPT_DIR/sim.sh" --wave la_tb "$@"
