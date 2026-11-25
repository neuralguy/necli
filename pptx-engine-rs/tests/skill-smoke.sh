#!/usr/bin/env bash
# Executable end-to-end verification of examples used by pptx-rust-mastery.
set -euo pipefail
ENGINE="${1:-$(cd "$(dirname "$0")/.." && pwd)/target/debug/pptx-engine}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
INPUT="$WORK/deck.pptx"
PNG="$WORK/preview.png"
call() { printf '%s\n' "$1" | "$ENGINE"; }
call "{\"cmd\":\"new\",\"out\":\"$INPUT\",\"overwrite\":false}" > "$WORK/new.json"
call "{\"cmd\":\"apply\",\"path\":\"$INPUT\",\"out\":\"$INPUT\",\"operations\":[{\"op\":\"insert_blank_slide\",\"slide_index\":1},{\"op\":\"add_text\",\"slide_index\":0,\"text\":\"Quarterly Review\",\"transform\":{\"x\":750000,\"y\":650000,\"cx\":10300000,\"cy\":900000},\"style\":{\"font_size\":34,\"bold\":true}},{\"op\":\"add_shape\",\"slide_index\":1,\"shape\":\"roundRect\",\"text\":\"42% growth\",\"fill\":{\"type\":\"solid\",\"color\":\"#EAF2FF\"},\"transform\":{\"x\":650000,\"y\":1300000,\"cx\":5500000,\"cy\":1800000}}]}" > "$WORK/apply.json"
call "{\"cmd\":\"summary\",\"path\":\"$INPUT\"}" > "$WORK/summary.json"
call "{\"cmd\":\"inspect\",\"path\":\"$INPUT\",\"slideIndex\":1}" > "$WORK/inspect.json"
call "{\"cmd\":\"validate\",\"path\":\"$INPUT\"}" > "$WORK/validate.json"
call "{\"cmd\":\"renderPng\",\"path\":\"$INPUT\",\"slideIndex\":1,\"fitWidthPx\":960,\"out\":\"$PNG\"}" > "$WORK/render.json"
python3 - "$WORK" <<'PY'
import json,sys,pathlib,zipfile
p=pathlib.Path(sys.argv[1])
a={key:json.loads((p/(key+'.json')).read_text()) for key in ('new','apply','summary','inspect','validate','render')}
for key,v in a.items(): assert v['ok'],(key,v)
assert a['summary']['slide_count']==2
assert a['inspect']['element_count']==1
assert a['validate']['valid'] and a['validate']['errors']==0,a['validate']
assert len(a['apply']['results'])==3
assert (p/'preview.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
with zipfile.ZipFile(p/'deck.pptx') as z: assert z.testzip() is None
print('PASS: native Rust skill workflow, 2 slides, PNG, OOXML, integrity')
PY
