#!/usr/bin/env bash
# Open a capture in a waveform viewer with every channel already added.
# Usage: ./scripts/view.sh [--gtkwave|--surfer|--pulseview] [capture.vcd]
# Default viewer: gtkwave, falling back to surfer.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/oss-cad-common.sh"

viewer=""
vcd=""
while (($#)); do
    case "$1" in
        --surfer|--gtkwave|--pulseview) viewer="${1#--}" ;;
        --help|-h)
            echo "Usage: $0 [--gtkwave|--surfer|--pulseview] [capture.vcd]"
            exit 0
            ;;
        *) vcd="$1" ;;
    esac
    shift
done

vcd="${vcd:-capture.vcd}"
[[ -f "$vcd" ]] || { echo "error: capture not found: $vcd" >&2; exit 2; }

if [[ -z "$viewer" ]]; then
    if command -v gtkwave >/dev/null 2>&1; then viewer=gtkwave; else viewer=surfer; fi
fi
need_tool "$viewer"

# signal names from the VCD header, e.g. "la.ch0 la.ch1 ... la.trigger"
mapfile -t signals < <(awk '/\$enddefinitions/ { exit }
                            $1 == "$scope" { scope = $3 }
                            $1 == "$var"   { print scope "." $5 }' "$vcd")

case "$viewer" in
    surfer)
        exec surfer "$vcd" -C "scope_add la; zoom_fit"
        ;;
    gtkwave)
        prepare_build_dirs
        # a save file lists the traces; this works on builds without Tcl (-S)
        save="$BUILD_DIR/view.gtkw"
        {
            echo "@28"
            printf '%s\n' "${signals[@]}"
        } > "$save"
        exec gtkwave --rcvar 'do_initial_zoom_fit yes' "$vcd" "$save"
        ;;
    pulseview)
        exec pulseview -I vcd -i "$vcd"
        ;;
esac
