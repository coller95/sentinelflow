#!/usr/bin/env bash
# grid.sh — screenshot $DISP and overlay a labelled coordinate grid, so you
# can read off click points when they drift (new resolution, map, or patch).
# Usage: ./grid.sh [step] [x0 y0 x1 y1]    e.g. ./grid.sh 25 0 100 520 300
# Output: $SHOTDIR/grid.png (full) and grid-crop.png (the region, 3x).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

STEPPX="${1:-50}"; X0="${2:-0}"; Y0="${3:-0}"; X1="${4:-0}"; Y1="${5:-0}"
full="$(shot grid-src)"
PYBIN="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.venv/bin/python"
[ -x "$PYBIN" ] || PYBIN=python3

"$PYBIN" - "$full" "$SHOTDIR" "$STEPPX" "$X0" "$Y0" "$X1" "$Y1" <<'PY'
import sys, cv2
src, outdir, step, x0, y0, x1, y1 = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:8])
img = cv2.imread(src); H, W = img.shape[:2]
for x in range(0, W, step):
    cv2.line(img,(x,0),(x,H),(0,255,0),1)
    cv2.putText(img,str(x),(x+1,12),cv2.FONT_HERSHEY_SIMPLEX,0.32,(0,255,255),1)
for y in range(0, H, step):
    cv2.line(img,(0,y),(W,y),(0,255,0),1)
    cv2.putText(img,str(y),(1,y+12),cv2.FONT_HERSHEY_SIMPLEX,0.32,(0,255,255),1)
cv2.imwrite(f"{outdir}/grid.png", img)
if x1 > x0 and y1 > y0:
    crop = img[y0:y1, x0:x1]
    crop = cv2.resize(crop,(crop.shape[1]*3,crop.shape[0]*3),interpolation=cv2.INTER_NEAREST)
    cv2.imwrite(f"{outdir}/grid-crop.png", crop)
    print(f"grid.png + grid-crop.png (region {x0},{y0}..{x1},{y1}) in {outdir}")
else:
    print(f"grid.png in {outdir}")
PY
