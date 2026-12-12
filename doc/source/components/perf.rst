.. _perf:

AVL-LPDDR Performance and Host Traffic
======================================

Performance Figures
-------------------

The :any:`Performance <avl_lpddr._perf.Performance>` component measures the channel as the
monitor sees it. It is off by default:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_perf", True)

At the end of the run it logs a summary and writes ``env.agent.perf.json`` and
``env.agent.perf.csv`` (``<path>.perffile`` renames them). The figures are:

* **Bandwidth**: data bytes read and written per second over the window from the first
  command to the last burst, in total, per rank and per bank group. LPDDR6 counts the 256 data
  bits of each 24-beat packet; LPDDR5X counts the DQ width per beat.
* **Utilisation**: the fraction of the window the data bus carried beats.
* **Latency**: from each READ or WRITE command to its data being complete, as a
  distribution (count, minimum, mean, 50th, 90th and 99th percentile, maximum).
* **Pages**: each READ or WRITE is a hit (its row was already open and in use), a miss (an
  ACTIVATE to an idle bank came first) or a conflict (a PRECHARGE closed another row of the
  bank before that ACTIVATE).
* **Maintenance**: refresh and refresh-management commands by kind and, per rank, the
  fraction of bank time they kept banks busy (tRFC / tRFM at the CK in use).
* **Turnarounds**: changes from reads to writes and back, and the mean idle data-bus time
  at each change.

The ``lpddr6-host-traffic`` example writes:

.. code-block:: text

    window 12289.28 ns: 69 reads, 117 writes; 0.484 GB/s (0.18 read, 0.305 write); data bus busy 5.8%
    read latency (command to data complete): min 26.281 / p50 26.281 / p90 26.281 / max 26.281 ns
    write latency (command to data complete): min 16.041 / p50 16.041 / p90 16.041 / max 16.041 ns
    pages: 92 hits, 61 misses, 33 conflicts (hit rate 49.5%)
    maintenance: {'REFab': 32}; banks blocked rank0_overhead 36.45%, rank1_overhead 36.45%
    turnarounds: 40 read->write, 41 write->read, mean data-bus gap 66.244 ns

The CSV has one ``metric, value`` row per figure (``bandwidth_gbs.read``,
``latency_ns.read.p90``, ``page.conflict`` and so on). The figures describe the bus as
observed: they say what a controller DUT achieved, not how it scheduled.

The same figures come from a trace file (``cfg.has_trace``) after the run:

.. code-block:: bash

    avl-lpddr-trace env.agent.trace.csv --perf --data-rate 6400 --perf-out perf

The trace does not record the configuration, so the tool infers the generation from the
command names, tCK from the commands' times and cycles, and the beat width from the data;
``--wck-ratio`` gives LPDDR5X's WCK:CK (default 4), and ``--data-rate`` lets it time refresh
for the maintenance overhead. A DATA row is timed when the monitor captured the burst, so
latencies from a trace match the component's.

Host Traffic
------------

A :any:`HostAdapter <avl_lpddr._host.HostAdapter>` drives the controller sequence from host
transactions instead of rank, bank, row and column. An
:any:`AddressMap <avl_lpddr._host.AddressMap>` turns a byte address into those fields: the
lowest bits select a byte within one burst, and the fields follow in the order given, least
significant first. The default ``("col", "bank", "rank", "row")`` keeps consecutive bursts in
one row; ``("bank", "col", "rank", "row")`` spreads them over the banks.

.. code-block:: python

    amap = avl_lpddr.AddressMap(self.spec, ranks=2)
    host = avl_lpddr.HostAdapter(self.env.agent.scoreboard, amap, self, policy="open_page")
    req = host.submit(avl_lpddr.HostRequest("write", 0x1000, data=bytes(64)))
    host.submit(avl_lpddr.HostRequest("read", 0x1000, length=64))
    await host.run()

A :any:`HostRequest <avl_lpddr._host.HostRequest>` is a read or write of whole bursts with an
``id`` the requester keeps; ``rdata`` holds a read's data once ``done`` is set. The policy is
``"in_order"`` or ``"open_page"``, which issues first a queued request whose rows are all open,
never past an older request to the same burst, and not past one request more than
``max_bypass`` times.

Every request is told to the scoreboard before it is issued (``expect_write`` /
``expect_read``, see :doc:`scoreboard`), and a read expects what the host last wrote at each
burst, so the bus is checked against the host's view of memory rather than its own history.
With no sequence the adapter only does that: ``expect()`` describes the traffic a controller
DUT was asked to carry, as ``lpddr6-dut-controller`` does. The adapter is protocol-neutral; an
AVL bus UVC (an AXI agent, for example) can sit in front of it and turn its transactions into
``HostRequest`` objects.

Host Responses
--------------

The bus checks show that the right data crossed the memory interface; they do not show that
the controller handed the right data and status to its host. With ``responses=True`` the
adapter checks that side too. The test reports what the controller returned with
``response(id, addr, data, status)`` (from the DUT's host port), and the adapter compares it
with its own model of the host's memory:

- read data must equal what the host last wrote at each burst, independently of what the
  DRAM bus carried;
- responses with one ``id`` return in request order;
- given the memory model (``mdrv``), the status must agree with the array faults it holds:
  ``"error"`` for a read the device's on-die ECC cannot correct, ``"ok"`` or ``"corrected"``
  for one it corrects. A read of a burst with an uncorrectable fault is told to the
  scoreboard by address only, since its bus data is corrupt.

A request without a response at the end of the test is reported, and fails the test with
``cfg.strict``; ``expected_errors`` counts the response errors a negative test makes. When
the adapter issues the requests itself (``run()``), the sequence's results are its
responses.

.. code-block:: python

    host = avl_lpddr.HostAdapter(self.agent.scoreboard, amap, responses=True, mdrv=self.agent.mdrv)
    host.expect(avl_lpddr.HostRequest("read", addr, length=amap.burst_bytes))
    # when the DUT returns the read on its host port:
    host.response(0, addr, data)

``lpddr6-dut-controller`` takes each read from the toy controller's read-data port this way,
with a single-bit array fault the device corrects; ``lpddr6-host-traffic`` adds a read of an
uncorrectable fault answered ``"ok"``, and responses out of order and with the wrong data, as
deliberate errors.
