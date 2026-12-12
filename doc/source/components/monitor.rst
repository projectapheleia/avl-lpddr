.. _monitor:

AVL-LPDDR Monitor
=================

.. inheritance-diagram:: avl_lpddr._monitor
    :parts: 2

The :any:`Monitor <avl_lpddr._monitor.Monitor>` is a passive component that observes the bus and turns what it sees into
:any:`SequenceItem <avl_lpddr._item.SequenceItem>` items. It works the same whichever side the DUT is on, and it is on by
default.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_monitor", True)

The monitor decodes CS and CA with its own command sampler. It never relies on the
controller or memory driver, so it reports what is on the pins, not what a driver meant to
send.

Observed Transactions
---------------------

Each command produces one item with its mnemonic, fields, rank, and the cycle and time it
was seen. The monitor shadows the state of every rank, so a READ or WRITE item also carries
the row the ACTIVATE opened (field ``_row``) and the flat bank index (``_bank``).

Commands that move data produce the item twice. It is written to ``item_export`` as soon as
the command has been decoded, and written again to ``data_export`` once its burst has been
captured RL or WL later. The second time it carries the data.

``item.data`` is the logical data: DBI is decoded and any link ECC correction applied, so it
can be compared with what a sequence wrote. For a MASK WRITE, ``item.dmi`` holds the byte
masks, which the memory and scoreboard apply when they update storage. ``item.pin_dq`` and
``item.pin_dmi`` keep what was on the pins.

The shadow state also follows the MRWs on the bus, so the data coding and the read latency
of each read track the mode registers the DUT programs.

Strobe-Referenced Capture
-------------------------

With ``cfg.strobe_capture`` (the default) the monitor logs every change of the data and
strobe pins and samples each beat at the strobe edge that actually arrived, not at the
nominal RL / WL time: a write beat at the WCK edge nearest its nominal time (plus
``cfg.wck2dqi_ps``; on the WCK of its byte when ``lpddr_if`` has one pair per byte), a read
beat half a UI after the RDQS edge of its lane (one RDQS pair per byte on LPDDR5X; with the
LPDDR6 pre-shift, the edge that much earlier; at the LPDDR6 2:1 WCK:RDQS ratio, where RDQS
toggles every two UI, an odd beat one UI after the even beat's edge). So the scoreboard sees
what a device would latch, and a DUT whose strobes are wrong but whose data happens to be
right at the nominal times is caught.

``item.strobe_errors`` lists what was wrong with a burst's strobes, which the checker reports
(``cfg.check_strobes``): a missing or extra edge within a beat, write DQ changing within
``cfg.dq_eye_ps`` (default a quarter UI) of its WCK edge, read DQ more than
``cfg.rdqs_skew_ps`` (default a quarter UI) from its RDQS edge. ``item.rdqs_errors`` lists
how a read's RDQS waveform differs from the one MR10 programs: low through the static
preamble, the toggles of the toggling preamble, the level of each beat (every UI, or every
two at the LPDDR6 2:1 WCK:RDQS ratio) and the toggling or static postamble. Reads with RDQS
disabled (MR22 / MR20 OP[1:0] = 00B) are sampled at the nominal times. An LPDDR5X write X carries no data: the monitor publishes the all-ones /
all-zeros bytes the memory stores.

.. code-block:: python

    # A controller DUT that launches write DQ on its WCK edges: sample half a UI later
    avl.Factory.set_variable("*.agent.cfg.wck2dqi_ps", 80)

Exports
-------

The monitor has three exports:

* ``item_export``: every command, at decode time.
* ``data_export``: data commands again, with their data.
* ``reset_export``: ``(level, cycle)`` on every RESET_n change.

The agent connects all three to the checker, the scoreboard, the coverage collector and the
trace. Each item carries the command's number in ``txn``, which the trace uses to link the
rows of one command. A component of your own connects the same way:

.. code-block:: python

    self.agent.monitor.data_export.connect(self.my_component.item_port)
