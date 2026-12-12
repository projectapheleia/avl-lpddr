.SILENT:
MAKEFILES := $(shell find */* -type l -name Makefile)
SIMS      := $(patsubst %/Makefile,%/sim,$(MAKEFILES))
CLEANS    := $(patsubst %/Makefile,%/clean,$(MAKEFILES))

%sim: %Makefile
	rm -f $(dir $<).passed $(dir $<)results.xml; \
	touch $(dir $<).failed; \
	$(MAKE) -C $(dir $<) sim > $(dir $<)/sim.log 2>&1; \
	if [ $$? -ne 0 ] || ! grep -q '<testcase' $(dir $<)results.xml 2>/dev/null; then \
		echo "$(dir $<) : FAILED"; \
	else \
		grep -E '<(failure|error|skipped)[ />]' $(dir $<)/results.xml > /dev/null 2>&1; \
		if [ $$? -ne 0 ]; then \
			echo "$(dir $<) : PASSED"; \
			touch $(dir $<).passed; \
			rm -f $(dir $<).failed; \
		else \
			echo "$(dir $<) : FAILED"; \
		fi \
	fi; \
	test -f $(dir $<).passed || [ "$(MAKECMDGOALS)" = "sim" ]

# The same on Icarus Verilog (four-state): build, results and markers kept apart
%sim-icarus: %Makefile
	rm -f $(dir $<).passed_icarus $(dir $<)results_icarus.xml; \
	touch $(dir $<).failed_icarus; \
	$(MAKE) -C $(dir $<) SIM=icarus SIM_BUILD=sim_build_icarus COCOTB_RESULTS_FILE=results_icarus.xml sim \
		> $(dir $<)/sim_icarus.log 2>&1; \
	if [ $$? -eq 0 ] && grep -q '<testcase' $(dir $<)results_icarus.xml 2>/dev/null \
		&& ! grep -qE '<(failure|error)[ />]' $(dir $<)results_icarus.xml; then \
		echo "$(dir $<) : PASSED (icarus)"; touch $(dir $<).passed_icarus; rm -f $(dir $<).failed_icarus; \
	else \
		echo "$(dir $<) : FAILED (icarus)"; \
	fi; \
	test -f $(dir $<).passed_icarus || [ "$(MAKECMDGOALS)" = "sim-icarus" ]

.PHONY: sim-icarus
sim-icarus: $(patsubst %/Makefile,%/sim-icarus,$(MAKEFILES))
	pass_count=$$(find . -name '.passed_icarus' | wc -l | tr -d ' '); \
	fail_count=$$(find . -name '.failed_icarus' | wc -l | tr -d ' '); \
	echo "$$pass_count tests passed, $$fail_count tests failed (icarus)"; \
	test $$fail_count -eq 0

%clean: %Makefile
	$(MAKE) -C $(dir $<) clean > /dev/null 2>&1
	rm -f $(dir $<).passed $(dir $<).failed $(dir $<).passed_icarus $(dir $<).failed_icarus

.PHONY: list
list: $(MAKEFILES)
	@$(foreach dep, $^, echo $(dep);)

.PHONY: sim
sim: $(SIMS)
	pass_count=$$(find . -name '*.passed' | wc -l | tr -d ' '); \
	fail_count=$$(find . -name '*.failed' | wc -l | tr -d ' '); \
	echo "$$pass_count tests passed, $$fail_count tests failed"; \
	test $$fail_count -eq 0

.PHONY: clean
clean: $(CLEANS)
	@echo "Clean complete"
