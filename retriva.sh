#!/bin/sh
# Run Retriva from source on Linux. Raw disk access needs root:  sudo ./retriva.sh
cd "$(dirname "$0")" && exec python3 -m retriva "$@"
