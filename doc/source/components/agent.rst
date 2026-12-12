.. _agent:

AVL-LPDDR Agent
===============

.. inheritance-diagram:: avl_lpddr._agent_cfg
    :parts: 1

.. inheritance-diagram:: avl_lpddr._agent
    :parts: 1

AVL-LPDDR does not contain an environment. The :any:`Agent <avl_lpddr._agent.Agent>` is designed to drop into an
existing AVL environment, and one agent serves one ``lpddr_if``: an LPDDR6 sub-channel or an
LPDDR5X channel, with any number of ranks.

The agent has an active controller side, an active memory side and a set of passive
components. Which of them are built is decided by :any:`AgentCfg <avl_lpddr._agent_cfg.AgentCfg>`, set through the factory
(see :ref:`configuration`).

.. graphviz::

    digraph agent {
        rankdir=LR;
        node [shape=box, fontname="Helvetica", fontsize=10];
        edge [fontname="Helvetica", fontsize=9];

        seq  [label="ControllerSequence"];
        sqr  [label="Sequencer\n(sqr)"];
        cdrv [label="ControllerDriver\n(cdrv)"];
        bus  [label="lpddr_if\nCK CS CA WCK\nDQ DMI RDQS", shape=box3d];
        mdrv [label="MemoryDriver\n(mdrv)"];
        mon  [label="Monitor"];
        chk  [label="Checker"];
        sb   [label="Scoreboard"];
        cov  [label="Coverage"];
        trc  [label="Trace"];

        seq -> sqr -> cdrv;
        cdrv -> bus [dir=both];
        bus -> mdrv [dir=both];
        bus -> mon;
        mon -> chk [label="item / data / reset"];
        mon -> sb  [label="item / data / reset"];
        mon -> cov [label="item / data / reset"];
        mon -> trc [label="item / data / reset"];
        sb -> trc [label="memory updates"];
        chk -> trc [label="violations"];
    }

Every component that needs it shares one :any:`Spec <avl_lpddr._spec.Spec>` (the generation, speed and timing
the configuration selects) and one cycle counter, so they all agree on the cycle number of
each CK edge.

Configuring the Agent
---------------------

The interface handle is the only required setting. The generation is taken from the
``GENERATION`` parameter of ``lpddr_if``.

.. code-block:: python

    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)

To verify a **controller DUT**, the UVC acts as the memory:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_memory", True)

To verify a **memory DUT**, the UVC acts as the controller and runs its sequence:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_controller", True)

To exercise the UVC on its own (loopback), enable both sides:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)

With neither side enabled the agent is **passive**: it only observes a bus driven by two
DUTs. The monitor, checker and scoreboard are on by default; coverage and trace are off.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_scoreboard", False)
    avl.Factory.set_variable("*.agent.cfg.has_coverage", True)
    avl.Factory.set_variable("*.agent.cfg.has_trace", True)

The checker, scoreboard, coverage and trace hang off the monitor, so they need
``has_monitor``. Coverage also reads the annotations the checker adds to each item, so it
needs ``has_checker`` as well; without it the agent warns and builds no coverage.

.. note::

    :any:`AgentCfg <avl_lpddr._agent_cfg.AgentCfg>` selects the components and the device model (speed, latencies,
    timing). The bus widths and number of ranks come from the parameters of the RTL
    interface (see :ref:`configuration`).

With a controller, the agent's run phase starts the sequence and holds an objection while it
runs, then for a fixed run-off of RL + WL + 32 CK cycles so the last bursts can complete. A
sequence that pipelines commands with ``wait="issue"`` should wait for their responses before
it returns.

Sub-Components
--------------

.. toctree::
   :maxdepth: 1

   controller
   memory
   dfi
   checks
   monitor
   checker
   scoreboard
   coverage
   trace
   perf
   coding
   codec
   spec
