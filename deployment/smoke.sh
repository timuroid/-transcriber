#!/bin/sh
# Offline media and test suite check for the already-built release image.
set -eu
cd "$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
./deployment/fetch-model.sh gigaam models
test -f models/wespeaker/model.onnx
test -f fixtures/three-voices.wav
docker run --rm --network none --read-only --shm-size 512m \
  --tmpfs /tmp:mode=1777,size=536870912 \
  -e MEETING_DATA_DIR=/tmp/data -e PYTHONPATH=/app/code -e GIGAAM_MODEL_DIR=/models/gigaam-v4 \
  -v "$PWD/models/gigaam-v4:/models/gigaam-v4:ro" \
  -v "$PWD/models/wespeaker/model.onnx:/home/transcriber/.wespeaker/en/model.onnx:ro" \
  -v "$PWD/fixtures/three-voices.wav:/sample.wav:ro" \
  meeting-transcriber:1.0.0-rc.1 sh -ec '
    python -m unittest discover -s code/tests
    python code/pipeline.py /sample.wav --output /tmp/output --backend gigaam --speakers 3
    python -c "import json; d=json.load(open(\"/tmp/output/transcript.json\")); assert d[\"model\"] == \"gigaam-v4-rnnt\" and d[\"num_speakers\"] == 3 and d[\"utterances\"]"
  '
