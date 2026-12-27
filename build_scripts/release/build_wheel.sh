#!/bin/bash
# Builds what both packages install: Ganja itself, and the library versions in
# uv.lock, so that a release goes on installing the versions it was tested with.
set -euo pipefail
cd "$(dirname "$0")/../.."

rm -f dist/ganja-*.whl
uv build --wheel

# Left to the installer: PyTorch and its companions, whose versions differ by
# graphics card, and onnx-weekly, a nightly build that may not stay published.
uv export --frozen --quiet --extra ai --no-default-groups --no-emit-project \
    --no-hashes --no-annotate --no-header \
    | grep -vE '^(torch|torchaudio|torchvision|triton|onnx-weekly|nvidia-[a-z0-9-]+|cuda-[a-z-]+)==' \
    > dist/constraints.txt
