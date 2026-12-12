# Copyright 2026 Apheleia
#
# Description:
# Common cocotb Makefile for the avl-lpddr examples. Each example links its Makefile here.

VERILOG_SOURCES      += $(shell avl-lpddr-get-verilog) $(wildcard $(CURDIR)/rtl/*.sv)
VERILOG_INCLUDE_DIRS +=
COMPILE_ARGS         +=

TOPLEVEL             := example_hdl
export PYTHONPATH    := $(CURDIR)/cocotb

COCOTB_TEST_MODULES  ?= example

# Questa / ModelSim workaround
VSIM_ARGS            += -lib work

ifeq ($(SIM), icarus)
COMPILE_ARGS         += -DAVL_LPDDR_IF_AS_MODULE
endif

ifeq ($(SIM), verilator)
EXTRA_ARGS           += --trace --trace-structs --timing --assert -Wno-fatal
COMPILE_ARGS         += --timescale 1ps/1ps
endif

COCOTB_RANDOM_SEED   ?= 1
export COCOTB_RANDOM_SEED

# Each checker writes check_evidence.<agent>.json (rules checked, checks fired) for the catalogue
AVL_LPDDR_EVIDENCE   ?= 1
export AVL_LPDDR_EVIDENCE

# An example may add its own settings (defines, plusargs) in example.mk
-include $(CURDIR)/example.mk

include $(shell cocotb-config --makefiles)/Makefile.sim

clean::
	rm -rf cocotb/__pycache__/
	rm -rf memory_dump.* *.txt *.xml check_evidence.*.json coverage*.json *.csv *.log *.yaml *.vcd *.fst *.png html transcript modelsim.ini ucli.key
