#!/usr/bin/env bash
# Show or set the amdgpu performance level of the AMD iGPU.
# See docs/plans/amd-890m-vulkan-and-zig-build.md (section 4)
#
# Usage: scripts/amd-890m/sysfs-perf.sh show|high|auto
#   show   print the card and its current level
#   high   force the highest clocks (needs sudo, resets on reboot)
#   auto   back to the driver default (needs sudo)
set -euo pipefail

find_card() {
    local c
    for c in /sys/class/drm/card[0-9]; do
        if [[ "$(cat "$c/device/vendor" 2>/dev/null)" == "0x1002" && -e "$c/device/power_dpm_force_performance_level" ]]; then
            echo "$c"
            return 0
        fi
    done
    return 1
}

card="$(find_card)" || { echo "error: no AMD card with power_dpm_force_performance_level found" >&2; exit 1; }
file="$card/device/power_dpm_force_performance_level"

case "${1:-}" in
    show)
        echo "$(basename "$card"): $(cat "$file")"
        ;;
    high|auto)
        echo "$1" | sudo tee "$file" > /dev/null
        echo "$(basename "$card"): $(cat "$file")"
        ;;
    *)
        echo "usage: $0 show|high|auto" >&2
        exit 1
        ;;
esac
