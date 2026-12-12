.. _coding:

AVL-LPDDR Data Coding
=====================

Data travels through the UVC in two forms. A sequence writes and reads **logical data**, one
integer per beat, DQ_WIDTH bits wide. What is on the pins can differ: data bus inversion
(DBI) flips bytes, a masked write marks bytes not to write, and LPDDR6 adds check bits.

:any:`DataCoding <avl_lpddr._coding.DataCoding>` converts between the two forms, and every component uses it. The controller
driver encodes writes and decodes reads, the memory driver does the opposite, and the
monitor decodes both. As a result ``item.data`` is always logical data, and the scoreboard
compares logical data. ``item.pin_dq`` and ``item.pin_dmi`` keep what was on the pins.

Which coding applies is decided by the mode registers, as the device sees them at the
command. Each component follows the MRWs on the bus, so when a controller DUT turns DBI on,
the UVC memory and monitor follow it without any configuration. MRR, WFF, RFF and RDC are
never coded.

Enabling Features
-----------------

A UVC controller turns a feature on with an MRW. :any:`set_feature <avl_lpddr._sequence.ControllerSequence.set_feature>` writes one named
mode-register field and keeps the register's other fields:

.. code-block:: python

    # LPDDR6
    await self.set_feature("EDBI_WR", 1)
    await self.set_feature("DBI_RD", 1)

    # LPDDR5X
    await self.set_feature("dbi_wr", 1)
    await self.set_feature("dbi_rd", 1)

Read DBI and read link protection add to the read latency. Every component takes the read
latency of each read from the mode registers, so the bus timing follows. An explicit
``cfg.rl`` is used as it is, whatever the options.

LPDDR6 Packets
--------------

LPDDR6 has no DMI pin. A BL24 burst is 24 beats of 12 DQ, and 256 of its 288 bits are data.
The remaining 32 bits, on DQ4, DQ5, DQ10 and DQ11 in beats 8-11 and 20-23, carry system meta
and the DBI flags or check bits when those features are on. With the features off they are
not data: :any:`random_data <avl_lpddr._sequence.ControllerSequence.random_data>` leaves them 0, and they read back as 0.

With read or enhanced write DBI on, the 256 data bits travel in 16 groups that are inverted
(or, for writes, XORed with a pattern from MR93 / MR94) when they would carry too many ones.
A BL48 burst is two packets. LPDDR6 has no masked write.

LPDDR5X DBI and Masked Writes
-----------------------------

LPDDR5X has one DMI pin per byte lane. With DBI on, a byte with more than four ones travels
inverted with DMI high.

A MASK WRITE takes its byte masks in ``dmi``: bit L set means byte L is not written. With
write DBI off the controller drives DMI high on a masked byte; with write DBI on it marks a
masked byte by DMI low and five or more ones on DQ. The lpddr5x-dbi-mask example shows the
logical data the sequence sees beside the pins:

.. literalinclude:: ../../../examples/lpddr/lpddr5x-dbi-mask/cocotb/example.py
    :language: python
    :lines: 40-49

Link Error Injection
--------------------

Both generations can protect the data on the link with check bits. The controller driver
adds them to writes and the memory driver to reads; the receiving side corrects a
single-bit error.

- **LPDDR6** puts the check bits of each packet in the DBI-flag slots. Write ECC corrects a
  single-bit error; write EDC detects errors without correcting them. The memory records
  write errors in MR97 and raises ALERT when MR99 enables it.
- **LPDDR5X** sends them beside the data: on RDQS_t for writes (covering DQ and DMI) and on
  DMI for reads. The memory counts write errors in MR43 and keeps the syndromes of the
  latest one in MR44 and MR45.

To test how a DUT handles link errors, ``cdrv.inject_write`` and ``mdrv.inject_read`` flip
pins of the next coded burst, after encoding. Each takes a list of ``(beat, bit)``; bit
``DQ_WIDTH + L`` is DMI lane L, and on an x16 LPDDR5X write bit ``DQ_WIDTH + 2 + L`` is
RDQS_t lane L. The lpddr6-link-ecc example corrupts one bit of a write and checks the memory's
response:

.. literalinclude:: ../../../examples/lpddr/lpddr6-link-ecc/cocotb/example.py
    :language: python
    :lines: 61-70

The lpddr5x-link-ecc example does the same on LPDDR5X and reads back the error registers:

.. literalinclude:: ../../../examples/lpddr/lpddr5x-link-ecc/cocotb/example.py
    :language: python
    :start-at: # Single-bit DQ write error
    :end-before: # Single-bit DMI error

An injected error also leaves the check bits on the pins wrong, which the checker reports,
so a test that injects errors states them in ``cfg.expected_errors``.

LPDDR6 System Meta
------------------

With system meta on, the meta bits of each packet are logical data and
:any:`random_data <avl_lpddr._sequence.ControllerSequence.random_data>` fills them. They are not stored in the array but in a per-bank meta data
register, which a sequence saves to and restores from the array with
:any:`meta_write <avl_lpddr._sequence.ControllerSequence.meta_write>` and :any:`meta_read <avl_lpddr._sequence.ControllerSequence.meta_read>`. The scoreboard keeps its own model of
the registers and compares the meta bits of every read. The lpddr6-meta example shows the
round trip.

Checks and Limitations
----------------------

The checker reports bursts whose coding breaks the rules: DBI flags that do not match the
data, writes carrying more ones than DBI allows, non-data slots not low, a MASK WRITE with
the data mask disabled, check bits that do not match, and feature combinations the standard
prohibits, such as write DBI together with write link protection.

LPDDR5X write data copy, read data copy and write X are modelled: a copy-hit group carries
its reference byte on DQ0 / DQ8 with the hit marked by the CAS (writes) or on DM (reads), and
a write X stores all ones or zeros per byte with no data on DQ. The full rules, including the
LPDDR6 packet layout and the system meta timing, are in the :any:`DataCoding <avl_lpddr._coding.DataCoding>` API
documentation.
