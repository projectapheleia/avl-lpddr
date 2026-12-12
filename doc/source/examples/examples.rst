.. _examples:

Examples
========

Every example is a directory under ``examples/lpddr`` with an ``rtl`` directory (the top level
and any DUT) and a ``cocotb/example.py`` test.

The waveforms on this page are taken from the examples, run with Verilator: each shows the
property the example is there to demonstrate. They summarise the VCD and the agent's command
trace. Long idle stretches are cut short (the wavy breaks). The command names on the CA row,
and the "running" and "toggling" bands of WCK and RDQS, are annotations rather than pin
values, and an undriven DQ means neither side drives it (the resolved bus then reads 0).

The diagrams are generated with ``doc/tools/wavedrom_from_sim.py`` from an example run with
``cfg.has_trace`` set; its header explains how to pick a window.

Running an Example
------------------

.. code-block:: bash

    cd examples/lpddr/lpddr6-loopback
    make sim

``make sim`` in ``examples`` runs them all, saves each example's output to ``sim.log`` and
prints a pass / fail summary. With Verilator every example also writes ``dump.vcd``.

A complete example is short. This is the LPDDR6 loopback, where the agent is both the
controller and the memory:

.. literalinclude:: ../../../examples/lpddr/lpddr6-loopback/cocotb/example.py
    :language: python
    :lines: 7-

Connecting a DUT
----------------

These examples are the starting point for bringing up a design. Each DUT is a minimal
SystemVerilog design, written from the standard independently of the Python library. They are
small bring-up designs, not reference implementations.

===============================  ================================================================
Example                          Shows
===============================  ================================================================
``lpddr6-dut-controller``        An LPDDR6 controller DUT. The agent is the memory and checks it;
                                 the host requests the DUT was given are checked end to end on the
                                 bus, and the data the DUT returns on its read-data port is
                                 checked against the host's writes (``HostAdapter`` responses),
                                 with a single-bit array fault the device corrects
``lpddr6-dut-controller-init``   The same controller initialising a reset-faithful device (ZQ
                                 latch, MR1 latency code), checked with
                                 ``cfg.preset = "qualification"``
``lpddr6-dut-memory``            An LPDDR6 memory DUT. The agent is the controller and checks it
``lpddr5x-dut-controller``       An LPDDR5X controller DUT (bank groups, WCK:CK 4:1, 6400 Mbps)
``lpddr5x-dut-memory``           An LPDDR5X memory DUT
``lpddr6-dfi``                   A controller with a DFI-style interface and no PHY (the test plays
                                 it): the UVC's DFI PHY model drives the pins and answers the
                                 init, update, PHY master, low-power and frequency-change
                                 handshakes; training data and ALERT go over the DFI; PHY- and
                                 controller-evaluated read training, a refresh issued by the PHY
                                 model as master and a clock stop; four DFI errors on purpose
``lpddr5x-dfi``                  LPDDR5X behind the DFI at 1:2, with WCK gated by ``dfi_wck_en``;
                                 writes with write link ECC carry their check bits on
                                 ``dfi_wrdata_mask`` and ``wrdata_par``; data selects and
                                 frequency-change signals driven, read training, PHY-master
                                 refresh and a clock stop
``lpddr6-dfi-errors``            LPDDR6 behind the DFI at 1:8: traffic round-trips, then twelve
                                 DFI errors on purpose (handshakes, enables, data selects,
                                 frequency-change signals, a command in a stopped CK) and a
                                 failing read training answered on ``dfi_rdlvl_resp``
===============================  ================================================================

The LPDDR6 controller DUT generates its own CK, and the agent follows the period it measures:
timing in ns is converted at it, and a CK faster than the band allows (625 ps at 6400 Mbps)
is reported. The test also tells the scoreboard what the controller was asked to do, so each
write and read is checked against the request end to end. The controller opens a row, writes
with WS=1 on the WRITE, which starts WCK2CK synchronisation. WL counts from the command's
second rising edge to the first write sampling point; the controller launches each beat half
a unit interval before it is sampled, so the data starts just before the end of WL:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|.............."}, {"name": "CS", "wave": "01.0|.............."}, {"name": "CA (decoded)", "wave": "x=.x|..............", "data": ["WRS"]}, {"name": "", "node": "..A......B........."}, {"name": "WCK", "wave": "l...|.2..........l.", "data": ["running"]}, {"name": "DQ", "wave": "z...|....3.....z...", "data": ["write data"]}, {"name": "RDQS", "wave": "z...|.............."}], "config": {"hscale": 1}, "edge": ["A<->B WL"]}

The read back is the same shape. The agent, as the memory, returns the data RL cycles after the
command with a toggling RDQS preamble before it:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|...|.........."}, {"name": "CS", "wave": "01.0|...|.........."}, {"name": "CA (decoded)", "wave": "x=.x|...|..........", "data": ["RDS"]}, {"name": "", "node": "..A........B......."}, {"name": "WCK", "wave": "l...|.2.|..........", "data": ["running"]}, {"name": "DQ", "wave": "z...|...|..5.....z.", "data": ["read data"]}, {"name": "RDQS", "wave": "z...|...|.2......z.", "data": ["toggling"]}], "config": {"hscale": 1}, "edge": ["A<->B RL"]}

An LPDDR5X controller synchronises WCK differently: a CAS command with WS_WR or WS_RD goes
exactly one cycle before the WRITE or READ.

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|........."}, {"name": "CS", "wave": "01.0|........."}, {"name": "CA (decoded)", "wave": "x==x|.........", "data": ["CAS", "WR"]}, {"name": "", "node": "..A.....B....."}, {"name": "WCK", "wave": "l...|.2.....l.", "data": ["running"]}, {"name": "DQ", "wave": "z...|..3..z...", "data": ["write data"]}, {"name": "RDQS", "wave": "z...|........."}], "config": {"hscale": 1}, "edge": ["A<->B WL"]}

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|...|........"}, {"name": "CS", "wave": "01.0|...|........"}, {"name": "CA (decoded)", "wave": "x==x|...|........", "data": ["CAS", "RD"]}, {"name": "", "node": "..A........B....."}, {"name": "WCK", "wave": "l...|.2.|......l.", "data": ["running"]}, {"name": "DQ", "wave": "z...|...|..5.z...", "data": ["read data"]}, {"name": "RDQS", "wave": "z...|...|.2..z...", "data": ["toggling"]}], "config": {"hscale": 1}, "edge": ["A<->B RL"]}

Controller and Memory Loopback
------------------------------

With both ``has_controller`` and ``has_memory`` set, the agent talks to itself. This is the
quickest way to try a sequence or a configuration before a DUT is available.

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-loopback``            MRW / MRR, BL24 writes and reads to all 16 banks, and BL48
``lpddr5x-loopback``           The same on LPDDR5X: bank groups, WCK:CK 4:1, 8533 Mbps, BL16 and
                               BL32
``lpddr5x-8b-random``          The smallest test: no sequence of its own, the default body runs
                               random write / read pairs (LPDDR5 8-bank mode, BL32)
``lpddr-codec``                Encoding and decoding every command of both truth tables, and
                               LPDDR6 CA parity catching a flipped bit
``lpddr-known-answers``        The UVC checked against vectors derived independently from the
                               standards: command encodings, the timing of every speed bin, and
                               link ECC, EDC and DBI computed from the standards' matrices
``lpddr6-pin-vectors``         Hand-written CS / CA vectors and BL48 beat placement checked on
                               the pins at 6400 Mbps (gapless) and 8333 Mbps (interleaved), and
                               hand-written CA fed to the memory model
``lpddr6-profile``             12800 and 14400 Mbps, which JESD209-6 leaves without latencies,
                               with an illustrative device profile (``cfg.profile``): BL24 and
                               interleaved BL48 traffic at the profile's RL / WL, read DBI, an
                               FSP switch and a clock change to 14400 Mbps, all strict; and an
                               inconsistent profile rejected with every problem listed
``lpddr-config-matrix``        Ten agents in one simulation, one per configuration: both
                               generations, low and high speed bands, one and two ranks, the
                               three LPDDR5X organisations and x8, DBI and link ECC, DQ and
                               non-target ODT, an FSP switch, FIFO training, power-down and
                               self refresh, and reset-faithful boot, all with ``cfg.strict``
``lpddr6-throughput``          Back-to-back reads and writes in the 10667 Mbps bin, with the
                               share of time DQ carries data
``lpddr6-host-traffic``        160 random host reads and writes by byte address through a
                               ``HostAdapter`` with open-page-first reordering, each checked as
                               a host intent, on two ranks; the performance figures, and the
                               same counts from the trace file
=============================  ================================================================

An LPDDR6 command takes two CK cycles. The agent's controller waits at least tRCDw after the
ACTIVATE before the WRITE, and WL counts from the WRITE's second rising edge:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p.....|....|.........."}, {"name": "CS", "wave": "01...0|.1.0|.........."}, {"name": "CA (decoded)", "wave": "x=.=.x|.=.x|..........", "data": ["ACT1", "ACT2", "WRS"]}, {"name": "", "node": "...A....BC......D....."}, {"name": "WCK", "wave": "2.l...|....|.2........", "data": ["running", "running"]}, {"name": "DQ", "wave": "z.....|....|...3......", "data": ["write data"]}, {"name": "RDQS", "wave": "z.....|....|.........."}], "config": {"hscale": 1}, "edge": ["A<->B tRCDw", "C<->D WL"]}

On LPDDR5X in bank-group mode a BL32 read comes in two halves with a gap between them, which
another bank group's burst may fill:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p....|...|............"}, {"name": "CS", "wave": "0.1.0|...|.........10."}, {"name": "CA (decoded)", "wave": "x.==x|...|.........=x.", "data": ["CAS", "RD32", "PRE"]}, {"name": "WCK", "wave": "l....|.2.|............", "data": ["running"]}, {"name": "DQ", "wave": "z....|...|..5.z.5.z...", "data": ["read data", "read data"]}, {"name": "RDQS", "wave": "z....|...|.2..z2..z...", "data": ["toggling", "toggling"]}], "config": {"hscale": 1}}

To keep DQ busy, ``lpddr6-throughput`` issues each command with ``wait="issue"``, so the
sequence does not wait for read data, and sends each command to a different bank group. BL24
bursts are then tCCD_S (6 nCK) apart and follow each other without a gap. Above 6400 Mbps a
BL48 read fills the gap in the previous one, and the third read waits until the pair has
finished. In the 10667 Mbps bin DQ carries data all the time: 13.9 GB/s per sub-channel at
the simulated 10417 Mbps (the agent rounds tCK up to 384 ps). When four commands in a row go
to the same bank group they are tCCD_L (10 nCK) apart instead, and DQ carries data two thirds
of the time:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|....|....|....|.......|................................."}, {"name": "CS", "wave": "01.0|.1.0|.1.0|.1.0|....1.0|.1.0...............1.0...1.0....."}, {"name": "CA (decoded)", "wave": "x=.x|.=.x|.=.x|.=.x|....=.x|.=.x...............=.x...=.x.....", "data": ["RDL BG0", "RDL BG1", "RDL BG2", "RDL BG3", "RDL BG0", "RDL BG1", "RDL BG2", "RDL BG3"]}, {"name": "", "node": ".A....B....C................................................."}, {"name": "WCK", "wave": "l...|....|....|....|.2.....|.................................", "data": ["running"]}, {"name": "DQ", "wave": "z...|....|....|....|.......|....3.....4.....3.....4.....5....", "data": ["BG0", "BG1", "BG0", "BG1", "BG2"]}, {"name": "RDQS", "wave": "z...|....|....|....|.......|...2.............................", "data": ["toggling"]}], "config": {"hscale": 1}, "edge": ["A<->B 6 nCK", "B<->C 18 nCK"]}

Data Features
-------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-dbi``                 The non-data bits of an LPDDR6 packet, read DBI, enhanced write
                               DBI with default and custom patterns, BL24 and BL48
``lpddr5x-dbi-mask``           MASK WRITE with and without DBI, read and write DBI on the pins,
                               and a MASK WRITE with the data mask disabled (an expected error)
``lpddr6-link-ecc``            Link ECC on writes and reads, injected single- and double-bit
                               errors, the MR97 fault bits and ALERT, and EDC mode
``lpddr6-ca-parity``           A CA parity error: MR97 OP[5], the CA capture in MR125 / MR126,
                               ALERT and its release, and a device that does not raise ALERT
``lpddr6-meta``                System meta: the meta bits of each packet, and meta write and
                               meta read through the carve-out columns
``lpddr5x-data-copy``          Write data copy (only DQ0 / DQ8 carry a hit group), read data
                               copy with and without read DBI, write X, and a copy CAS with the
                               function off (an expected error)
``lpddr5x-link-ecc``           LPDDR5X link ECC: check bits on RDQS_t and DMI, injected DQ, DMI
                               and read errors, MR43-MR45, and the write link ECC tWTR
``lpddr6-memory-file``         The memory and the scoreboard preloaded from a Verilog hex file,
                               and the memory dumped to one at the end of the run
=============================  ================================================================

Above 6400 Mbps an LPDDR6 BL48 read is also sent as two 24-beat packets, with a 24 UI gap
between them. In this example read DBI is on, so RL is 50 nCK rather than 46: the agent
follows the read latency from the mode registers.

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p....|...|........................"}, {"name": "CS", "wave": "0.1.0|...|......................1."}, {"name": "CA (decoded)", "wave": "x.=.x|...|......................=.", "data": ["RDL", "ACT1"]}, {"name": "", "node": "...................A.....B........"}, {"name": "WCK", "wave": "l....|.2.|.......................l", "data": ["running"]}, {"name": "DQ", "wave": "z....|...|...5.....z.....5.....z..", "data": ["read data", "read data"]}, {"name": "RDQS", "wave": "z....|...|..2......z....2......z..", "data": ["toggling", "toggling"]}], "config": {"hscale": 1}, "edge": ["A<->B 24 UI gap"]}

This MASK WRITE has write DBI off. DMI carries one mask bit per byte and beat, and a byte
whose bit is high keeps its previous contents:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|......"}, {"name": "CS", "wave": "01.0|......"}, {"name": "CA (decoded)", "wave": "x==x|......", "data": ["CAS", "MWR"]}, {"name": "WCK", "wave": "l...|.2....", "data": ["running"]}, {"name": "DQ", "wave": "z...|..3..z", "data": ["write data"]}, {"name": "DMI", "wave": "z...|..3..z", "data": ["byte masks"]}], "config": {"hscale": 1}}

The test enables write link ECC and the MR99 alert, then injects a single-bit write error
with ``cdrv.inject_write``. The memory corrects it, sets MR97 OP[2] and raises ALERT. The READ
returns the corrected data, and the MRR of MR97 clears the fault and ALERT with it (the
register data it returns is outside this window):

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|..............|....|...|..............|...|."}, {"name": "CS", "wave": "01.0|..............|.1.0|...|..........1.0.|...|."}, {"name": "CA (decoded)", "wave": "x=.x|..............|.=.x|...|..........=.x.|...|.", "data": ["WRS", "RDS", "MRR MR97"]}, {"name": "DQ", "wave": "z...|...3......z...|....|...|..5.....z.....|...|.", "data": ["write data", "read data"]}, {"name": "ALERT", "wave": "0...|..........1...|....|...|............0.|...|."}], "config": {"hscale": 1}}

On LPDDR5X with write link ECC the controller also drives RDQS_t, which is then an input to
the memory: it carries the check bits for DQ and DMI of each 16 beats. DMI itself keeps its
usual job (here the data mask is on, so a WRITE drives it low):

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|......."}, {"name": "CS", "wave": "01.0|......."}, {"name": "CA (decoded)", "wave": "x==x|.......", "data": ["CAS", "WR"]}, {"name": "", "node": "..A.....B..."}, {"name": "WCK", "wave": "l...|.2.....", "data": ["running"]}, {"name": "DQ", "wave": "z...|..3..z.", "data": ["write data"]}, {"name": "DMI", "wave": "z...|..3..z.", "data": ["fixed low"]}, {"name": "RDQS_t (in)", "wave": "z...|..4..z.", "data": ["check bits"]}], "config": {"hscale": 1}, "edge": ["A<->B WL = 9"]}

With read link ECC the memory sends the data check bits on DMI, and the read latency comes
from the link ECC table (19 rather than 17 nCK at 6400 Mbps):

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|...|....."}, {"name": "CS", "wave": "01.0|...|....."}, {"name": "CA (decoded)", "wave": "x==x|...|.....", "data": ["CAS", "RD"]}, {"name": "", "node": "..A........B.."}, {"name": "WCK", "wave": "l...|.2.|.....", "data": ["running"]}, {"name": "DQ", "wave": "z...|...|..5.z", "data": ["read data"]}, {"name": "RDQS", "wave": "z...|...|.2..z", "data": ["toggling"]}, {"name": "DMI", "wave": "z...|...|.5..z", "data": ["check bits"]}], "config": {"hscale": 1}, "edge": ["A<->B RL = 19 (read link ECC)"]}

With system meta on, an RD-S to a carve-out column of an enabled row is a meta read: it loads
the bank's meta data register from the array and puts nothing on DQ. Only the RD-S after it
returns data:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|....|...|......."}, {"name": "CS", "wave": "01.0|.1.0|...|......."}, {"name": "CA (decoded)", "wave": "x=.x|.=.x|...|.......", "data": ["RDM", "RDS"]}, {"name": "WCK", "wave": "l...|....|.2.|.......", "data": ["running"]}, {"name": "DQ", "wave": "z...|....|...|..5....", "data": ["read data"]}, {"name": "RDQS", "wave": "z...|....|...|.2.....", "data": ["toggling"]}], "config": {"hscale": 1}}

``lpddr6-memory-file`` starts the memory from ``preload.vhex``. Each line is one column burst
unit, D[255:0] with D[7:0] last, and ``@`` gives the unit's byte address in the memory map (rank,
bank, row, then unit; see :py:class:`~avl_lpddr._memory.Memory`):

.. literalinclude:: ../../../examples/lpddr/lpddr6-memory-file/preload.vhex
    :language: none

The scoreboard loads the same file, so the first reads are checked against it. At the end of
the run the memory writes ``memory_dump.vhex`` in the same format, which the test loads back
into a new :py:class:`~avl_lpddr._memory.Memory` to compare:

.. literalinclude:: ../../../examples/lpddr/lpddr6-memory-file/cocotb/example.py
    :language: python
    :pyobject: test

WCK Synchronisation
-------------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-wck-always-on``       WCK always-on mode with CA parity: one sync at start-up, WCK held
                               running, synchronised again after power-down
=============================  ================================================================

By default the agent's controller starts WCK for each burst and lets it stop afterwards. In
always-on mode one CAS(WS=1) starts it, and it keeps running between bursts:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p.....|................|....|.."}, {"name": "CS", "wave": "01...0|...........1...0|.1.0|.."}, {"name": "CA (decoded)", "wave": "x=.=.x|...........=.=.x|.=.x|..", "data": ["CAS WS=1", "WRS", "ACT1", "ACT2", "WRS"]}, {"name": "WCK", "wave": "l.....|.2..............|....|..", "data": ["running"]}, {"name": "DQ", "wave": "z.....|...3......z.....|....|.3", "data": ["write data", "write data"]}, {"name": "RDQS", "wave": "z.....|................|....|.."}], "config": {"hscale": 1}}

Power-down entry stops WCK. After the exit the controller sends a NOP to restart CK
synchronisation, then a new CAS(WS=1) before the next data command:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p....|...|..........|........|...|....|."}, {"name": "CS", "wave": "0.1.0|...|.1....01.0|.1.....0|...|.1.0|."}, {"name": "CA (decoded)", "wave": "x.=.x|...|.=.x...=.x|.=.=.=.x|...|.=.x|.", "data": ["PDE", "PDX", "NOP", "ACT1", "ACT2", "CAS WS=1", "RDS"]}, {"name": "WCK", "wave": "2....|.l.|..........|........|.2.|....|.", "data": ["running", "running"]}, {"name": "DQ", "wave": "z....|...|..........|........|...|....|."}], "config": {"hscale": 1}}

Refresh and Power States
------------------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-refresh``             Automatic refresh across many shortened tREFI, during traffic and
                               long idles; self refresh with and without power-down; a warmer
                               device reporting a 0.5x refresh interval in MR4, which the
                               controller reads and follows
``lpddr5x-derating``           MR4 01101B: the controller and the checker derate tRCD and the
                               other core timing from the MRR that shows it, a READ at the
                               plain tRCD is reported (an expected error), and at 01001B the
                               plain values hold again
``lpddr6-init-powerdown``      Full initialisation without ``skip_init`` (shortened waits), a
                               reset mid-test, power-down entry and exit
``lpddr6-strict-init``         Reset-faithful boot (``cfg.strict_init``): a controller that skips
                               the ZQ latch and the latency codes is reported (expected errors)
``lpddr5x-deep-sleep``         Deep sleep from IDLE and from self refresh, left with ``srx()``
                               after tPDN, tXDSM_XP and tXSR_DSM; a PASR-masked segment lost
                               over self refresh (read unchecked) while segment 0 reads back;
                               and a deep sleep left too soon, a command in the VRCG window, an
                               ACTIVATE to a segment PARC masks and a PASR change in self
                               refresh (expected errors)
``lpddr6-pasr``                PASR (MR27) over self refresh and PARC over an all-bank REFRESH,
                               each losing its masked segment while segment 0 reads back; and
                               an ACTIVATE with PARC, a PASR change with a bank open, a command
                               in the VRCG window and a CK change sooner than tCKFSPE after an
                               FSP-OP switch (expected errors)
``lpddr5x-low-power-dvfs``     Clock stop in idle, self refresh and power-down; WCK suspend in
                               WCK always-on mode; an oscillator read after its run time;
                               DVFSQ entered at half the clock and left again; and a clock stop
                               with a bank active, an oscillator read while it runs, an MRW in
                               enhanced RDQS training mode and a ZQ latch after a ZQ reset in
                               DVFSQ (expected errors)
``lpddr5x-clock-halt``         A CK stopped for good past the refresh that may be postponed,
                               reported while it is still stopped; a long stop within it;
                               PDX at the restart edge against tCKCSH (expected errors); and
                               the stop accounting tested directly
=============================  ================================================================

When a refresh falls due inside ``idle()``, the controller precharges all banks, issues
REFab, and after the refresh recovery reopens the rows that were open (the first two are
shown). The example shortens tREFI to 1000 nCK:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p.....|............"}, {"name": "CS", "wave": "01...0|.1...0.1...0"}, {"name": "CA (decoded)", "wave": "x=.=.x|.=.=.x.=.=.x", "data": ["PREab", "REFab", "ACT1", "ACT2", "ACT1", "ACT2"]}, {"name": "", "node": "...A....B.........."}], "config": {"hscale": 1}, "edge": ["A<->B >= tRFCab"]}

Without ``skip_init``, ``power_up()`` waits tINIT3 after RESET_n is released, sends the NOP
that starts CK synchronisation, and waits tINIT5 before the first ACTIVATE. The checker
requires CK synchronisation and tINIT3 + tINIT5 from the reset release before array commands.
The example shortens the waits to 16, 40 and 20 nCK with ``cfg.timing_overrides``:

.. wavedrom::

    {"signal": [{"name": "RESET_n", "wave": "0.|.1.|....|......"}, {"name": "CK", "wave": "p.|...|....|......"}, {"name": "CS", "wave": "0.|...|.1.0|.1...0"}, {"name": "CA (decoded)", "wave": "x.|...|.=.x|.=.=.x", "data": ["NOP", "ACT1", "ACT2"]}, {"name": "", "node": "....A...B....C...."}], "config": {"hscale": 1}, "edge": ["A<->B tINIT3", "B<->C tINIT5"]}

Refresh Management
------------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr5x-rfm``                The memory reporting RFM required (``cfg.mr_defaults``), an RFMpb
                               at RAAIMT from the controller sequence, single-bank counters,
                               DRFM, and a DRFM without a sampled address and an ACT at RAAMMT
                               (expected errors)
``lpddr6-prac``                Activation counter initialisation, an alert back-off from eight
                               activations of a row and one from ALERT verification, serviced
                               by the sequence, and commands past tABO_ACT (expected errors)
=============================  ================================================================

When ALERT rises, the controller sequence reads MR85, finds the back-off flag, precharges and
issues the RFMab commands MR86 asks for; the memory releases ALERT tRFMab after the last::

    cycle 819: ALERT for an alert back-off; 2 RFMab needed after tABO_ACT (282 nCK)

.. literalinclude:: ../../../examples/lpddr/lpddr6-prac/cocotb/example.py
    :language: python
    :pyobject: PracSequence.body

Array Faults and Repair
-----------------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-ecs-ppr``             Faults injected into the memory array: on-die ECC correcting one
                               bit and flagging two (MR97 OP[3], ALERT), manual ECS scrubbing
                               and logging a row, auto ECS in REFab, hPPR and sPPR with undo,
                               and a guard key interrupted (expected errors); ECS visiting
                               every codeword (``cfg.ecs_full_scan``)
``lpddr6-mbist-prac``          Adaptive PRAC level C (threshold 7 of 10) after a full array
                               refresh, auto ECS paced by ``cfg.ecs_interval_ns``, MBIST-Test
                               finding an injected faulty row and MBIST-mPPR repairing it, clock
                               stop in idle and self refresh; and MBIST selected with a bank
                               active and an MRR while it runs (expected errors)
``lpddr6-ras-faults``          A device's own on-die ECC correcting two bits, data retention and
                               disturbance faults, an activation counter error reported in
                               MR85 / MR87-MR89, PRAC testing raising the back-off 32
                               activations after the counter initialisation, tECSint from tECS,
                               and a custom ECC policy's silent miscorrection (expected
                               mismatches)
``lpddr5x-ras-faults``         A MASK WRITE clearing the faults of the bytes it writes and
                               keeping those it masks, data retention, and disturbance with an
                               RFM restarting the count (expected mismatches)
``lpddr5x-ppr``                PPR of a faulty row: a wrong guard key that the device ignores,
                               the repair and its MR29 resource bit, and a PPR entry with a
                               bank open (expected errors)
=============================  ================================================================

The scoreboard is told how many reads will return faulty data
(``scoreboard.expected_mismatches``), and the sequence checks the ECS logs:

.. literalinclude:: ../../../examples/lpddr/lpddr6-ecs-ppr/cocotb/example.py
    :language: python
    :pyobject: EcsPprSequence.body

Frequency Set Points
--------------------

===============================  ================================================================
Example                          Shows
===============================  ================================================================
``lpddr6-fsp-switch``            FSP1 programmed with the next band's RL/WL code and FSP2 with
                                 DVFSL on, FSP-OP switched to each with traffic, and a command
                                 inside tFC (an expected error)
``lpddr5x-fsp-switch``           The same at 1600 Mbps with the MR1 / MR2 latency codes and DVFSC
``lpddr6-efficiency``            Dynamic efficiency mode: the secondary sub-channel's banks through
                                 SC, refresh of both sub-channels, and self refresh and an FSP
                                 switch in the mode (expected errors)
``lpddr6-dvfs``                  A CK frequency change: boot with ``cfg.strict_init``, FSP1 with
                                 the 1600 Mbps codes, CK halved and restored with
                                 ``change_clock()``, BL48 traffic across the 6400 Mbps
                                 interleave boundary both ways, and a CK too fast for the band
                                 and a change with a bank open (expected errors)
``lpddr6-shared-die``            Two sub-channel agents of one die (``cfg.die``): data written in
                                 efficiency mode through one reads back through the other, an
                                 array fault injected through one corrected and scrubbed through
                                 the other, shared activation counts, and a command on the
                                 sub-channel taken over (an expected error)
``lpddr6-efficiency-handover``   Efficiency mode handing sub-channel 1 between the two
                                 interfaces of a die: an open row read after entry with no
                                 ACTIVATE, MR0 OP[3] through SC = 1, Table 412 spacing between the
                                 sub-channels, refresh carried across, and Table 374 registers
                                 differing, two cross-sub-channel commands too close, a wake too
                                 soon and a tRAS from the other interface (expected errors)
===============================  ================================================================

Each set point is programmed while it is FSP-WR, with ``set_fsp(wr=n)`` and
``set_feature()``, then made the operating one with ``set_fsp(op=n)``. The controller
driver, the memory model, the monitor and the checker all take RL and WL from the operating
set point, and the checker logs each change::

    cycle 310 rank 0: RL=20 WL=12 from the mode registers of FSP1
    cycle 726 rank 0: RL=20 WL=10 from the mode registers of FSP2 (dvfsl)

.. literalinclude:: ../../../examples/lpddr/lpddr6-fsp-switch/cocotb/example.py
    :language: python
    :pyobject: FspSequence.body

Multiple Ranks
--------------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-multirank``           Two ranks: full initialisation, reads and writes alternating
                               between the ranks, one rank in power-down, refresh per rank
``lpddr5x-multirank``          Two ranks in WCK always-on mode, synchronised by one CAS sent to
                               both, then with DQ ODT on at the Table 376 spacing; three
                               deliberate errors (a read too soon, a write at the ODT-off
                               spacing with DQ ODT on, an overlapping sync)
``lpddr6-nt-odt``              Two ranks with DQ NT-ODT and dynamic write NT-ODT: notified
                               writes, ``checker.odt`` and ``checker.odt_timeline`` windows,
                               a powered-down rank notified and woken by PDX-NT, the Table 401 /
                               402 spacing with WCK always-on, WFF to RFF with the NT-ODT
                               form; and DBI on one rank only, a notification to a rank
                               without dynamic write NT-ODT, a CS pulse where PDX-NT is due
                               and a WRITE at the ODT-off spacing (expected errors)
=============================  ================================================================

The ranks share CA, DQ and WCK and have one CS each. In the default mode WCK belongs to one
rank at a time, so after rank 0's burst WCK stops and starts again for rank 1:

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|.....|...........|...|.........."}, {"name": "CS[0]", "wave": "01.0|.....|...........|...|.1.0......"}, {"name": "CS[1]", "wave": "0...|.1.0.|...........|...|.........."}, {"name": "CA (decoded)", "wave": "x=.x|.=.x.|...........|...|.=.x......", "data": ["RDS", "RDS", "WRS"]}, {"name": "WCK", "wave": "l...|...2.|.........l.|.2.|.........l", "data": ["running", "running"]}, {"name": "DQ", "wave": "z...|.....|..5.....z..|...|..5.....z.", "data": ["read data", "read data"]}, {"name": "RDQS", "wave": "z...|.....|.2......z..|...|.2......z.", "data": ["toggling", "toggling"]}], "config": {"hscale": 1}}

Training
--------

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-training``            READ DQ CALIBRATION with the reset and a programmed pattern, and
                               WFF / RFF through the 8-entry FIFO
``lpddr5x-training``           The same on LPDDR5X, with DMI as a FIFO lane
``lpddr6-cbt``                 Command bus training: PRBS packets, a corrupted lane flagged on
                               DQ, PRBS reset, VREF(CA) training, exit and normal traffic
``lpddr5x-cbt``                Command bus training mode 2: CA echo on DQ, VREF(CA) through DMI
``lpddr6-cs-training``         CS training: toggle patterns passing and failing on DQ7 / DQ6, a
                               late start, VREF(CS) through DQ10, a DQ9 pulse too short and a
                               pattern too soon after it, exit and normal traffic
``lpddr6-dcm``                 Duty cycle monitor: results on DQ2 / DQ3 for a 50%, 45% and 55%
                               WCK, then a flip before tDCMM and a READ during monitoring
``lpddr5x-dcm``                The same on LPDDR5X, with the results read from MR26
``lpddr6-wck-leveling``        WCK2CK leveling: a WCK phase sweep across the internal pulse
``lpddr5x-wck-leveling``       WCK2CK leveling at 2:1, sampling CK with short WCK bursts
``lpddr6-rdqs-osc``            WCK2DQI / WCK2DQO interval oscillators, enhanced RDQS training and
                               RDQS toggle modes, Rx offset calibration, and their errors
``lpddr5x-rdqs-osc``           The same on LPDDR5X, with an Rx offset calibration ended before
                               tOSCAL
``lpddr5x-phys-timing``        CA and CS a quarter tCK late (receive windows), a command before
                               VREF(CA) has settled, a ZQ latch before tZQCAL4 and a write
                               within tZQRESET (expected errors); the clean cases pass
``lpddr5x-training-faults``    Per-byte WCK2CK leveling with byte 1's WCK half a tCK late
                               inside the device (``WCK_LANES = 2``); a stuck leveling result,
                               an inverted and a late CBT echo and corrupted RDC data from the
                               memory model, each detected by the controller and reported by
                               the checker (expected errors)
``lpddr5x-parity-training``    Per-byte DCM with a detector offset on byte 1, a stuck DCM
                               result (expected errors), WCK-RDQS_t / parity training (RDQS_t
                               written by WFF, read back on DMI by RFF) and an ACTIVATE during
                               it (expected)
``lpddr6-calibration``         Rx offset calibration removing a receiver offset (a write
                               before it lands wrong), the ZQ update flag set by background
                               calibration and cleared by the latch, a CBT VREF latch held too
                               briefly (tDHtrain), and loopback of DQ2 on DQ5 checked bit by
                               bit, with an inverted output and an ACTIVATE in loopback
                               (expected errors); RESET_n leaves loopback
``lpddr5x-calibration``        Rx offset calibration, command-based ZQ calibration (ZQUF only
                               after an MPC ZQCAL start) and a CBT mode-2 VREF latch held too
                               briefly (an expected error)
``lpddr5x-margin-sweep``       Write delay, VREF(DQ) and WCK DCA sweeps against a memory model
                               with a receive window (``cfg.rx_eye``), each finding the device's
                               centre; the same with seeded jitter on DQ and WCK, whose pass
                               regions are narrower; a CA pin and a read DQ pin skewed (expected
                               errors)
=============================  ================================================================

Negative Tests
--------------

The strobe example shows the checks on the data strobes:

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-strobes``             Data sampled at the WCK and RDQS edges; a write with WCK half a UI
                               late and a read with RDQS 0.3 UI late; every RDQS waveform MR10
                               programs (toggling preambles, static postamble, 2:1 ratio,
                               pre-shift) read back clean, and the memory driving the wrong one
                               (expected errors)
``lpddr5x-wck-per-byte``       One WCK pair per byte (``WCK_LANES = 2``): each byte captured on
                               its own WCK, a quarter UI of lane skew, and half a UI reported
                               on lane 1 (an expected error)
=============================  ================================================================

A negative test makes errors on purpose and sets ``cfg.expected_errors`` to the number of
violations the checker must report (see :ref:`checker`).

=============================  ================================================================
Example                        Shows
=============================  ================================================================
``lpddr6-protocol-errors``     A tRCD violation, a READ to a closed bank, a broken MRW pair, an
                               ACTIVATE inside tRFCdb of a dual-bank refresh's second bank, a
                               dual-bank refresh naming one bank group twice, and a bank
                               refreshed twice in one round
``lpddr6-fault-campaign``      Four faults run by a seeded ``FaultCampaign``, each with the
                               checks it must trigger and its recovery, between rounds of clean
                               traffic
``lpddr6-negative-campaign``   Fourteen faults run by a seeded ``FaultCampaign``, one per core
                               timing rule (tRRD, tRAS, tRP, tRTP, tWR, tWTR, tCCD, tRFCab), a
                               row left open past tRAS(max), and per activation and self
                               refresh state check, each with the check it must trigger
``lpddr5x-negative-campaign``  The same on LPDDR5X in bank-group mode (thirteen faults, with
                               tRFCpb and a WRITE to a closed bank)
``lpddr-mr-legality``          Reserved encodings, RFU bits and encodings the operating mode
                               does not allow, written on LPDDR6 and LPDDR5X and each
                               reported; the same write as a warning with
                               ``cfg.mr_reserved = "warn"``
``lpddr-sva-rules``            The generated SystemVerilog rule checkers on an LPDDR6 and an
                               LPDDR5X interface: clean traffic fires none, then each of the
                               fourteen rules fires exactly once, as the UVC checker reports it
``lpddr5x-wck-errors``         A READ without sync, a sync CAS without its READ, a sync CAS while
                               in sync, and CAS(WS_OFF) inside a data window
``lpddr5x-refresh-errors``     With auto refresh off: too many refreshes postponed, too many in
                               one interval, two self refreshes with no refresh between them,
                               an ACTIVATE inside tRFCpb of the paired bank, and a bank pair
                               refreshed twice in one round
=============================  ================================================================

Here the READ has no CAS(WS_RD) in the cycle before it, so the memory is not in WCK2CK sync.
The checker reports it::

    cycle 151 rank 0 RD: RD without WCK2CK sync (needs CAS(WS_WR/WS_RD) 1 nCK before or
    CAS(WS_FS); sync ended after cycle 92) [JESD209-5C 7.2]

.. wavedrom::

    {"signal": [{"name": "CK", "wave": "p...|......"}, {"name": "CS", "wave": "0.10|......"}, {"name": "CA (decoded)", "wave": "x.=x|......", "data": ["RD"]}, {"name": "WCK", "wave": "l.2.|......", "data": ["running"]}, {"name": "DQ", "wave": "z...|..5.z.", "data": ["read data"]}, {"name": "RDQS", "wave": "z...|.2..z.", "data": ["toggling"]}], "config": {"hscale": 1}}
