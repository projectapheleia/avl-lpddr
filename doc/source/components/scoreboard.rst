.. _scoreboard:

AVL-LPDDR Scoreboard
====================

.. inheritance-diagram:: avl_lpddr._scoreboard
    :parts: 2

The :any:`Scoreboard <avl_lpddr._scoreboard.Scoreboard>` is a passive component that hangs off the :any:`Monitor <avl_lpddr._monitor.Monitor>` exports. It builds a
reference memory from the writes it observes and compares every observed read against it,
beat for beat. Because it works from the bus, it checks a controller DUT and a memory DUT
the same way. It is on by default.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_scoreboard", True)

What Is Compared
----------------

Data is compared in its logical form, after DBI, the data mask and link ECC have been
undone, so a read matches the data the sequence wrote whatever the mode registers select. A
MASK WRITE merges into what the location held before.

RFF reads are compared with a model of the device's 8-entry training FIFO, filled by the
WFFs the monitor saw. MRR and RDC reads are not compared; the checker judges RDC against the
pattern registers. Undriven or X/Z beats are reported by the checker, not here.

With LPDDR6 system meta on, the meta bits of each read are compared with a model of the
bank's meta data register.

Unwritten Data and Minimum Compares
-----------------------------------

The scoreboard compares every bit of a read whose value it knows. A unit that was never
written, an LPDDR6 meta carve-out unit with unknown entries, and the bytes a MASK WRITE
left uninitialised are left out, and the rest of the burst is still compared: a BL32 read
of one written unit and one unwritten unit is compared on the written unit. A read with no
known bit at all (or an unknown row) is counted as unchecked.
At the end of the test the scoreboard logs the number of reads compared, how many of them
on their known bits only and how many bytes that skipped, the mismatches and the unchecked
reads (``compares``, of which ``array_compares`` are array reads, ``partial_compares``,
``skipped_bytes``, ``mismatches``, ``unchecked``). Every mismatch is an error, and the test fails at the end if there was one.

A test that compares nothing says nothing about the data, so ``min_compares`` sets the
number of reads the test must compare at least. Without it, a test that compares no array
read gets a warning, and fails with ``cfg.strict``: MRR and FIFO compares check registers
and training paths, not the stored data.

.. code-block:: python

    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 17)

Host Intent
-----------

A bus-level scoreboard cannot see a controller that writes the right data to the wrong
address and reads it back from there. When the test knows what the controller was asked to
do, it tells the scoreboard; from the first expectation on, every write and read on the bus
must match the oldest outstanding request for its location, in address and data, and every
request must reach the bus by the end of the test:

.. literalinclude:: ../../../examples/lpddr/lpddr6-dut-controller/cocotb/example.py
    :language: python
    :start-after: self.raise_objection()
    :end-before: Clock(

``expect_mrr(ma, value, mask)`` checks the next MRR of a register, for example a status or
read-only value a memory DUT must return. The location is the one the bus shows (rank, linear
bank, row, column burst unit): the controller's address mapping is the test's to apply.

Reset
-----

By default the reference memory keeps its contents across RESET_n, as the UVC memory
driver does. If the memory forgets its contents on reset (``mdrv.clear_on_reset``), set
``clear_on_reset`` on the scoreboard too, so both agree:

.. code-block:: python

    avl.Factory.set_variable("*.agent.mdrv.clear_on_reset", True)
    avl.Factory.set_variable("*.agent.scoreboard.clear_on_reset", True)

Reset, power-down entry and self refresh with power-down always clear the training FIFO
model; reset also clears the meta data register model.
