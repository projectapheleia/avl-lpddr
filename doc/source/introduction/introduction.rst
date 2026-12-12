Welcome to AVL-LPDDR's Documentation
====================================

What is AVL?
------------

**AVL** is the Apheleia Verification Library.

For full details see `AVL Documentation <https://avl-core.readthedocs.io/en/latest/>`_.

What is LPDDR?
--------------

**LPDDR** is the JEDEC low-power DRAM interface used by mobile and embedded memory systems.
Only two generations are currently supported:

- **LPDDR6**, JESD209-6.
- **LPDDR5X**, JESD209-5C.

Earlier generations (LPDDR5, LPDDR4 and older) are not supported.

The standards are licensed documents and are available from `JEDEC <https://www.jedec.org>`_.

Why Use AVL-LPDDR?
------------------

AVL-LPDDR provides controller, memory and passive checking components for AVL testbenches.
One agent connects to one LPDDR6 sub-channel or LPDDR5X channel and can play either side of
the bus:

- To verify a **memory controller**, the agent acts as the memory. It answers commands, stores
  write data and returns read data.
- To verify a **memory model or device**, the agent acts as the controller. It generates the
  clocks and drives commands and write data from a sequence.

In both cases a passive monitor decodes the bus, a checker reports violations of the protocol
and timing rules it implements, and a scoreboard compares read data with the data written.

Both generations share one set of components. The differences between them, such as command
encodings, burst lengths, timing parameters and mode registers, are held in tables, one set
per generation. The agent is configured for one generation by its RTL interface and its
:ref:`configuration`.

A first test needs one interface, one rank and a few factory settings. The
:doc:`/quickstart/quickstart` shows the steps, and the :doc:`/examples/examples` include a
minimal controller and a minimal memory written in RTL, to use as connection templates.
