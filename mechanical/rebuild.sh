#!/bin/sh
# Run from any directory. "layout" checks revised boards and refreshes the PDF.
# "boards" also refreshes the populated exploded scene after a placement change.
# "render" rebuilds the CAD mesh cache, the DUT check and Blender deliverables.
# "devkit" checks the 48 placements then renders only the two DevKitC views.
# G1CTL can point to a locally built CLI. Otherwise build it from this checkout.
# "e28" checks the base PCB and builds only the separate contact study.
# Prerequisites: uv, Blender 5.1 CLI for rendering, and generated G1 KiCad boards.
# Set BLENDER to the executable path, G1_CJK_FONT to an embeddable CJK TTF.
set -eu
cd "$(dirname "$0")/.."
mode=${1:-all}
case "$mode" in
  all|geometry|layout|boards|render|e28|devkit) ;;
  *) echo 'usage: mechanical/rebuild.sh [all|geometry|layout|boards|render|e28|devkit]' >&2; exit 2;;
esac
stage=$(mktemp -d "${TMPDIR:-/tmp}/g1-mechanical.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=2
export VECLIB_MAXIMUM_THREADS=2
uv venv --python 3.12 "$stage/python"
python="$stage/python/bin/python"
uv pip install --python "$python" cadquery==2.6.1 reportlab==5.2.0 trimesh==5.2.6
if [ "$mode" = e28 ]; then
  "$python" mechanical/e28.py
  "$python" mechanical/e28_drawing.py
  exit 0
fi
if [ "$mode" = all ] || [ "$mode" = geometry ]; then
  "$python" mechanical/build.py --stage "$stage"
fi
if [ "$mode" = all ] || [ "$mode" = layout ] || [ "$mode" = boards ]; then
  "$python" mechanical/layout.py
  "$python" mechanical/drawing.py
fi
if [ "$mode" = all ] || [ "$mode" = render ] || [ "$mode" = devkit ]; then
  if [ -z "${G1CTL:-}" ]; then
    cargo build --manifest-path desktop/Cargo.toml --locked -p g1ctl --target-dir "$stage/host"
    G1CTL="$stage/host/debug/g1ctl"
  fi
  "$python" mechanical/devkit.py --g1ctl "$G1CTL"
fi
if [ "$mode" = all ] || [ "$mode" = render ] || [ "$mode" = boards ] || [ "$mode" = devkit ]; then
  if [ "$mode" != all ]; then
    "$python" mechanical/build.py --meshes-only --stage "$stage"
  fi
  "$python" mechanical/detail.py --stage "$stage"
  render_g1() {
    "${BLENDER:-blender}" -b -t 3 --factory-startup --python-exit-code 1 -P mechanical/render.py -- \
      --stage "$stage" --view "$1" --width "$2" --samples "$3" ${4:-}
  }
  if [ "$mode" != boards ]; then
    render_g1 align 2304 40
    render_g1 seated 2304 40
    if [ "$mode" = devkit ]; then exit 0; fi
    render_g1 pair 2560 42 --save
    render_g1 plan 2560 32
    render_g1 live 2508 40
    render_g1 stop 1860 24
    render_g1 edge 1920 32
  fi
  render_g1 exploded 1904 40 --save
fi
