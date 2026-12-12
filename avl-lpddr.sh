#!/bin/bash
# Copyright 2026 Apheleia
#
# Environment setup: source this file from the repository root.
#   source avl-lpddr.sh

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]:-$0}" )" && pwd )"
export AVL_LPDDR_ROOT="$SCRIPT_DIR"

pushd $AVL_LPDDR_ROOT 1>/dev/null
if [ ! -d .venv ]; then
    python3 -m venv .venv
fi
source ./.venv/bin/activate
python3 -m pip install -q --editable ".[dev]"
popd 1>/dev/null

# Default simulation setup
export CXXFLAGS=${CXXFLAGS:--std=c++17}
export SIM=${SIM:-verilator}
export TOPLEVEL_LANG=${TOPLEVEL_LANG:-verilog}
