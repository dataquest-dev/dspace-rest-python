#!/bin/bash
set -euo pipefail

# build and clean in this repository, never in the caller's working directory
cd "$(dirname "$0")"
rm -rf build dist
python -m build
python -m twine check dist/*
python -m twine upload dist/*