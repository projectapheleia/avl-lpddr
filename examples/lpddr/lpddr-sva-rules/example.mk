# Copyright 2026 Apheleia
#
# Description:
# The rule checkers of avl_lpddr_rules.sv run only with AVL_LPDDR_SVA_RULES defined.

ifeq ($(SIM), icarus)
COMPILE_ARGS += -DAVL_LPDDR_SVA_RULES
else
COMPILE_ARGS += +define+AVL_LPDDR_SVA_RULES
endif
