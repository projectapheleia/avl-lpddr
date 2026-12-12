Quickstart Guide
================

This guide will help you get started with AVL-LPDDR. It shows how to install the library, run
the examples, and connect the agent to your own controller or memory design.

Before you start this guide, you should have a basic understanding of
`AVL <https://avl-core.readthedocs.io/en/latest/>`_ and `cocotb <https://docs.cocotb.org/en/stable/>`_.

In order to run the examples you will need to have installed:

- `Python <https://www.python.org/downloads/>`_ 3.10 or later

- A HDL simulator
    - If you haven't licensed a commercial HDL simulator `Verilator <https://www.veripool.org/wiki/verilator>`_ is available as an open-source alternative.

- A waveform viewer
    - `GTKWave <http://gtkwave.sourceforge.net/>`_ is a popular open-source waveform viewer.

- `Graphviz <https://graphviz.gitlab.io/download/>`_, to build the documentation.

CocoTB 2.0
----------

AVL-LPDDR requires `CocoTB 2.0 <https://docs.cocotb.org/en/development/upgrade-2.0.html>`_ or later.

Installing From Source
----------------------

All required libraries, including AVL and cocotb, are listed in the pyproject.toml file.

.. code-block:: bash

    cd avl-lpddr

    # Standard build
    pip install .

    # Development build (documentation and test tools)
    pip install .[dev]

A script is provided to set up a Python virtual environment and install the library in editable
mode, with Verilator as the default simulator:

.. code-block:: bash

    cd avl-lpddr
    source avl-lpddr.sh

Building The Docs
-----------------

.. code-block:: bash

    cd doc
    make html
    <browser> build/html/index.html

Running the Examples
--------------------

The examples are located in the examples/lpddr directory. Each one has an ``rtl`` directory with
the top level (and any DUT) and a ``cocotb/example.py`` test.

To run one example:

.. code-block:: bash

    cd examples/lpddr/lpddr6-loopback
    make sim

To run all examples and print a pass / fail summary:

.. code-block:: bash

    cd examples
    make sim

To clean up the examples:

.. code-block:: bash

    cd examples
    make clean

``make sim`` in ``examples`` saves each example's output to ``sim.log``; for a single run use
``make sim > sim.log 2>&1``. With Verilator every example also writes a
`vcd <https://en.wikipedia.org/wiki/Value_change_dump>`_ file, ``dump.vcd``.

Simulators
~~~~~~~~~~

The regression runs on two simulators:

- **Verilator 5.048** (two-state), with ``make sim`` in ``examples``.
- **Icarus Verilog** 13 or later (four-state, so X and Z reach the UVC), with
  ``make sim-icarus`` in ``examples``. Each example's output goes to ``sim_icarus.log``,
  ``results_icarus.xml`` and ``sim_build_icarus``.

Icarus does not show a SystemVerilog interface's signals to cocotb, so for it the library
compiles ``lpddr_if`` and ``avl_dfi_if`` as modules (``+define+AVL_LPDDR_IF_AS_MODULE``,
which ``sim.mk`` sets for ``SIM=icarus``). Instantiation is the same, and a design reaches
the signals by hierarchical reference, as the DUT examples do; interface ports are not
available in that mode. The package needs only cocotb and the RTL in ``avl_lpddr/rtl``,
which has no modports, clocking blocks or tri-state nets. The examples' ``sim.mk`` carries
the usual Questa / ModelSim workaround, but commercial simulators have not been tried.

Connecting a Design
-------------------

The library provides the ``lpddr_if`` interface. Instantiate one per LPDDR6 sub-channel or
LPDDR5X channel, and add the library's RTL to your build with ``avl-lpddr-get-verilog``:

.. code-block:: makefile

    VERILOG_SOURCES += $(shell avl-lpddr-get-verilog)

.. code-block:: systemverilog

    lpddr_if #(.GENERATION(6)) lpddr_if();   // GENERATION(5) for LPDDR5X

The data pins are split by driver, so the interface does not rely on tri-state simulation,
and works in Verilator. The controller
drives the ``*_ctrl`` signals, the memory drives the ``*_mem`` signals, and ``dq``, ``dmi``,
``rdqs_t`` and ``rdqs_c`` carry the resolved values that both sides read. See
:ref:`configuration` for the full interface.

Connecting a Controller DUT
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Connect the controller's clocks, CS, CA and RESET_n to the interface, and its DQ output and
output enable to ``dq_ctrl`` and ``dq_ctrl_oe``. Its read data comes back on ``dq``,
``rdqs_t`` and ``rdqs_c``. The minimal controller example connects its pins like this:

.. literalinclude:: ../../../examples/lpddr/lpddr6-dut-controller/rtl/example_hdl.sv
    :language: systemverilog
    :lines: 9-

Then make the agent the memory:

.. code-block:: python

    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)

Connecting a Memory DUT
~~~~~~~~~~~~~~~~~~~~~~~

Connect the memory's inputs to the interface (``ck_t``, ``wck_t``, ``cs``, ``ca``, ``reset_n``
and ``dq``) and its outputs to the ``*_mem`` signals:

.. literalinclude:: ../../../examples/lpddr/lpddr6-dut-memory/rtl/example_hdl.sv
    :language: systemverilog
    :lines: 8-

Then make the agent the controller, and give it a sequence:

.. literalinclude:: ../../../examples/lpddr/lpddr6-dut-memory/cocotb/example.py
    :language: python
    :pyobject: BringUpSequence

.. code-block:: python

    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, BringUpSequence)

Checking the Result
~~~~~~~~~~~~~~~~~~~

The monitor, checker and scoreboard are on by default. Every protocol or timing error is
reported as it happens, and names the rule that was broken. At the end of the test the
checker fails the test unless the number of errors equals ``cfg.expected_errors`` (0 by
default).

The scoreboard can also require a minimum number of compared reads, so a test that reads
nothing does not pass by accident:

.. code-block:: python

    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 16)

Bring-up Settings
-----------------

Real initialisation takes milliseconds of simulated time. ``skip_init`` lets a test go straight
to its first ACTIVATE after the reset is released. The sequence must still call ``power_up()``,
which releases RESET_n.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.skip_init", True)

The checker expects refresh at the rate the standard requires. The agent's controller refreshes
on its own, but a controller DUT must do it itself. While it does not yet, turn the refresh
checks off:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.check_refresh", False)

The same applies to WCK2CK synchronisation, which a controller DUT must establish before
transferring data and renew when the sync window expires:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.check_wck", False)
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)

A controller DUT may program other read and write latencies than the configured speed's: the
agent follows the latency codes it writes, and the checker logs each change and warns about
a code for a band below the configured data rate. Set ``cfg.rl`` and ``cfg.wl`` only to pin
latencies the tables do not give. To show that a controller programs the latencies at all,
run with ``cfg.strict_init``; the DUT examples here use ``skip_init`` to stay short, and so
do not verify initialisation.

See :ref:`configuration` for every variable and :doc:`/examples/examples` for every example.
