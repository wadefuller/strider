#!/usr/bin/env bash
set -eu
python3 "$(dirname "$0")/../fixture.py" no_strength .
