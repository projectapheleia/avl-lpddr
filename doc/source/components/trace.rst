.. _trace:

AVL-LPDDR Trace
===============

.. inheritance-diagram:: avl_lpddr._trace
    :parts: 2

The :any:`Trace <avl_lpddr._trace.Trace>` is a passive component that records what happened
on the channel, so a failing test can be debugged from a file. It is off by default:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_trace", True)

It hangs off the :any:`Monitor <avl_lpddr._monitor.Monitor>` exports, the scoreboard (memory
updates and read checks) and the checker (violations). It writes two files named after the
component's path:

* ``env.agent.trace.csv``, one row per event, for ``avl-lpddr-trace``,
  `avl-trace-analysis <https://avl-core.readthedocs.io/en/latest/trace/trace.html>`_ or pandas
* ``env.agent.trace.log``, the same rows as aligned text, for reading and ``grep``

``<path>.text`` set to False leaves out the text log, and ``<path>.tracefile`` renames the
files. Both are flushed at the end of every timestep that has events, so they are complete
up to the moment a test stops, however it stops.

Events
------

=========  ====================================================================================
Event      Row
=========  ====================================================================================
``CMD``    A command, timed at its first rising edge: its location, a description (the row an
           ACTIVATE opens, the mode register fields an MRW sets or changes, the column units
           of a READ, the CAS operands...) and the checker's notes in brackets (timing slack,
           WCK2CK sync, refresh debt, CA parity, the CAS a READ or WRITE follows)
``WCK``    A rank's WCK2CK sync, as the checker follows it:

           * started: by which command, the cycles WCK is static, at half rate and at full
             rate, and where the data window ends, or that it is held (a sync CAS holds it
             until the next data command; in WCK always-on mode it stays on)
           * held by the LPDDR6 sync-off extension CAS, or a hold released by a data command
           * ended: data window over, CAS(WS_OFF), power-down, MPC CK sync off, another rank's
             sync on the shared WCK, or reset
           * assumed: a data command reported "without WCK2CK sync"; the checker judges the
             commands after it against its window

           The end of a window has a row of its own, timed at the first cycle after it. Like a
           sync lost to another rank, it has no ``txn``; its ``link`` names the command that
           started the sync (on LPDDR5X, the CAS before the data command). The row marks the
           end of the window for commands, not of the WCK pins, which may toggle a little
           longer through the postamble
``DATA``   The burst of a READ, WRITE, MRR or training command once captured, as logical data
           (DBI and data mask undone), with any undriven or X/Z beats
``MEM``    A change to the scoreboard's reference memory, one row per column burst unit: the
           data before (``was``) and after. A mask write shows the merged data, with bytes
           never written as ``--``. Meta writes, training FIFO writes and the clearing of the
           memory or a FIFO are recorded too
``MDR``    LPDDR6 system meta: a change to the scoreboard's model of a bank's meta data
           register, with its 16 entries before (``was``) and after, entry 0 first and
           unknown entries as ``----``. A write with meta sets the entries of its units, a meta
           read loads all 16 from a carve-out column, and reset clears them. The ``MEM`` row
           of a meta write lists the entries it stores, and the ``DATA`` row of a READ or
           WRITE with meta on gives the meta bits of each packet (``[meta 32bd]``). A write's
           row is timed at the end of its data, a meta read's at its command. A READ is checked
           against the entries as they were at its command; its ``CHECK`` row says, per unit,
           whether the meta bits were checked, and names the command that set each entry
``CHECK``  The scoreboard's verdict on a read: ``match``, ``MISMATCH`` with the beats that
           differ, or ``unchecked`` and why. It names the writes that stored the expected data
           (``written by``) and gives the ``expected`` and the received (``got``) data
``ERROR``  A checker violation. For a timing rule it names the earlier command the rule
           counts from
``RESET``  RESET_n changes; a reset lists the rows it closed
=========  ====================================================================================

Every row of a command carries its number (``txn``, ``#6`` in the text log) and its ``link``:
the ACTIVATE (ACT-1) that opened the row for a READ, WRITE, meta command or PRECHARGE, ACT-1
for ACT-2, MRW-1 for MRW-2, and for a WCK row the command that started the sync. A PRECHARGE all banks, or a reset, lists the ACTIVATEs it closed
under ``closes``. A location is written ``rank:bank:row:unit``, with the row and the column
burst unit in hex; a command that moves two units lists both.

This is the start of ``lpddr6-loopback``, with long lines cut short:

.. code-block:: text

       time (ns)    cycle  rk  txn     event  cmd         address                           link     detail
           5.440        8              RESET                                                         RESET_n high
          11.840       18  R0  #0      CMD    NOP                                                    no operation
          19.520       30  R0  #1      CMD    MRW1                                                   MR10
          20.800       32  R0  #2      CMD    MRW2                                          #1       MR10 = 0x5a (RDQS preamble/postamble): RDQS_PS=0, RDQS_RT=1, ...
          34.880       54  R0  #3      CMD    MRR                                                    read MR10  [slack=0, wck: started by the command, to cycle 95]
          34.880       54  R0  #3      WCK    MRR                                           #3       WCK2CK sync started by MRR: WCK static from cycle 72, half rate from cycle 78, full rate from cycle 80; data window to cycle 95
          61.040       54  R0  #3      DATA   MRR                                                    MR10 = 0x5a  data: 05a 05a 05a ...
          61.760       96  R0  #4      CMD    ACT1        0:0                                        activate, first half
          61.760       96  R0          WCK                                                  #3       WCK2CK sync ended: data window over after cycle 95 (last data command MRR at cycle 54)
          63.040       98  R0  #5      CMD    ACT2        0:0:0x0100                        #4       open row 0x100
          72.000      112  R0  #6      CMD    WRS         0:0:0x0100:0x00                   #4       write BL24 units 0x0  [slack=0, wck: started by the command, to cycle 137]
          72.000      112  R0  #6      WCK    WRS         0:0:0x0100:0x00                   #6       WCK2CK sync started by WRS: WCK static from cycle 120, half rate from cycle 126, full rate from cycle 128; ...
          87.840      112  R0  #6      DATA   WRS         0:0:0x0100:0x00                   #4       write data  data: 6f7 2ce 1de ...
          87.840      112  R0  #6      MEM    WRS         0:0:0x0100:0x00                   #4       write  was: unwritten  data: 6f7 2ce 1de ...
          88.640      138  R0          WCK                                                  #6       WCK2CK sync ended: data window over after cycle 137 (last data command WRS at cycle 112)
         ...
         516.160      806  R0  #52     CMD    RDS         0:0:0x0100:0x00                   #4       read BL24 units 0x0  [slack=0, wck: started by the command, to cycle 847]
         542.320      806  R0  #52     DATA   RDS         0:0:0x0100:0x00                   #4       read data  data: 6f7 2ce 1de ...
         542.320      806  R0  #52     CHECK  RDS         0:0:0x0100:0x00                   #4       match  written by #6

A read that returns the wrong data says where it differs and which write it should have
returned:

.. code-block:: text

         324.720      466  R0  #13     CHECK  RDS         0:2:0x0055:0x03                   #1       MISMATCH: beat 5 expected 96f got 97f  written by #3  expected: ...  got: ...

The trace needs the monitor. Without the scoreboard there are no ``MEM`` or ``CHECK`` rows, and
without the checker no ``ERROR`` rows or notes. The file is in the order the rows were
written, which in dense traffic is not quite time order: a command's row is timed at its first
edge but written when it is complete.

Following a Transfer
--------------------

``avl-lpddr-trace`` prints parts of the CSV as text-log lines, in time order. ``--txn`` gives
one transfer: the command with its data, memory updates, check and errors, the ACTIVATE that
opened its row and the PRECHARGE that closed it:

.. code-block:: text

    $ avl-lpddr-trace env.agent.trace.csv --txn 71
       time (ns)    cycle  rk  txn     event  cmd         address                           link     detail
         987.200     1542  R0  #69     CMD    ACT1        0:3                                        activate, first half
         988.480     1544  R0  #70     CMD    ACT2        0:3:0x0200                        #69      open row 0x200  [slack=0]
         997.440     1558  R0  #71     CMD    WRL         0:3:0x0200:0x08 0:3:0x0200:0x09   #69      write BL48 units 0x8,0x9  [slack=0, ...]
        1017.120     1558  R0  #71     DATA   WRL         0:3:0x0200:0x08 0:3:0x0200:0x09   #69      write data  data: b86 c7d ...
        1017.120     1558  R0  #71     MEM    WRL         0:3:0x0200:0x08                   #69      write  was: unwritten  data: b86 c7d ...
        1017.120     1558  R0  #71     MEM    WRL         0:3:0x0200:0x09                   #69      write  was: unwritten  data: db0 a9d ...
        1060.160     1656  R0  #73     CMD    PRE                                                    precharge all banks  closes #4 #7 #10 #69 ...

The number of an ACT-1 gives the life of its row instead, with every command that used it and
their data, memory updates and checks; the number of a PRECHARGE all banks gives the rows it
closed. In the text log, ``grep ' #69 '`` finds the same rows: every row whose command, link
or ``closes`` list is ``#69``.

Finding Memory Updates
----------------------

``--addr`` selects the rows at a location given as ``rank``, ``rank:bank``,
``rank:bank:row`` or ``rank:bank:row:unit`` (decimal or ``0x`` hex), ``fifo:rank`` for a training FIFO, or
``mdr:rank:bank`` for a meta data register. A rank, bank or row address includes the
bank's meta data register; a register's history includes the meta writes that store it and
the reads checked against it. It includes what acts on the whole rank: PRECHARGE and REFRESH all banks,
resets and memory clears. ``--mem`` keeps only memory updates and read checks, which gives
the history of what the location held and what was read from it; on its own, ``--mem`` lists
every memory update and check.

.. code-block:: text

    $ avl-lpddr-trace env.agent.trace.csv --addr 0:3:0x200:9 --mem
       time (ns)    cycle  rk  txn     event  cmd         address                           link     detail
           5.440        8              RESET                                                         RESET_n high
        1017.120     1558  R0  #71     MEM    WRL         0:3:0x0200:0x09                   #69      write  was: unwritten  data: db0 a9d ...
        1059.440     1608  R0  #72     CHECK  RDL         0:3:0x0200:0x08 0:3:0x0200:0x09   #69      match  written by #71

``--errors`` lists each violation and read mismatch after the command it concerns, and
``--wck`` (optionally with a rank) the WCK2CK sync history with the WCK errors, pin errors
included. It is the quickest way to see why a READ was reported "without WCK2CK sync": the
rows before it say when and how the sync ended, and a pin error's cycles can be set against
the preamble cycles of the start row. A sync command's number (a CAS, PDE, SRE or MPC) given to
``--txn`` shows the life of the sync it started or ended. The selections can be combined. The same searches work with ``grep`` on the text log
(``grep ' MEM .*0:3:0x0200:'``) or with ``avl-trace-analysis``, whose ``--query`` takes the
CSV columns:

.. code-block:: bash

    avl-trace-analysis --tracefile env.agent.trace.csv --query "event == 'MEM' and bank == 3 and row == 512"

``link`` holds one number, so ``link == 69`` selects a row's commands; the lists in
``closes`` and ``writer`` are text (``closes.str.contains('69')``).

CSV Columns
-----------

=================  ===========================================================================
Column             Content
=================  ===========================================================================
``_timestamp_``    Time of the event in ns (``time_ps`` in ps)
``_path_``         The trace component's path (the avl trace column)
``cycle``          CK cycle of the command (for every row of it)
``rank``           Rank (CS)
``txn``            The command's number
``event``          ``CMD``, ``WCK``, ``DATA``, ``MEM``, ``MDR``, ``CHECK``, ``ERROR`` or ``RESET``
``cmd``            Command mnemonic
``bank``, ``bg``,  Flat bank index, bank group and bank in the group (none for commands
``ba``             without a bank)
``row``, ``col``   Row and first column burst unit, as numbers
``addr``           The location text, one ``rank:bank:row:unit`` per unit (``fifo:rank:entry``
                   for the training FIFO, ``mdr:rank:bank`` for a meta data register, ``all``
                   for a memory clear)
``link``           Number of the command this one belongs to (for ``WCK``, the command that
                   started the sync)
``closes``         Numbers of the ACTIVATEs a PRECHARGE all banks or a reset closed
``writer``         Numbers of the writes that stored the data a read was checked against
``prev``           Number of the earlier command a timing violation counts from
``lat``            RL or WL the data command was timed with, in nCK
``detail``         The description, the read check or the violation message
``note``           The checker's annotations
``old``, ``data``  Beats in hex: before and after for ``MEM``; the burst for ``DATA``; the
                   received data for ``CHECK``. For ``MDR``, the 16 entries before and after
``expected``       The data a read was expected to return
``fields``         The command's fields as decoded
=================  ===========================================================================

With LPDDR6 system meta on, ``MEM`` and ``CHECK`` show the data as the scoreboard compares it,
with the meta slots cleared, so they differ from the ``DATA`` row in those slots.
