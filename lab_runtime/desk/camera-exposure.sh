#!/usr/bin/env bash
set -eu

cameras=()
for node in /sys/class/video4linux/video*; do
  [[ -r "$node/name" && -r "$node/index" ]] || continue
  name=$(<"$node/name")
  if [[ ${name,,} == *"a4tech fhd 1080p pc camera"* && $(<"$node/index") == 0 ]]; then
    cameras+=("/dev/${node##*/}")
  fi
done

if (( ${#cameras[@]} != 2 )); then
  printf 'Expected two A4Tech FHD capture devices, found %d.\n' "${#cameras[@]}" >&2
  exit 1
fi

for cam in "${cameras[@]}"; do
  v4l2-ctl -d "$cam" --set-ctrl=auto_exposure=1
  v4l2-ctl -d "$cam" --set-ctrl=exposure_time_absolute=80,gain=0
  v4l2-ctl -d "$cam" --get-ctrl=auto_exposure,exposure_time_absolute,gain
done
