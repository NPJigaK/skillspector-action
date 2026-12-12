#!/usr/bin/env bash
set -euo pipefail

# Preserve the image's no-bytecode and unbuffered output settings in isolated mode.
exec python -I -B -u -m skillspector_action
