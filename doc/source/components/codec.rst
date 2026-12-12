.. _codec:

AVL-LPDDR Command Codec
=======================

The :any:`CommandCodec <avl_lpddr._codec.CommandCodec>` turns a named command into the values of CS and CA on each clock edge,
and turns sampled CS and CA values back into a command. One codec class serves both
generations: the truth table of the generation, and for LPDDR5X its bank organisation,
supply the encodings.

The components use it for you. The controller driver encodes every command it issues with the shared
codec, and the monitor and memory driver each sample and decode the bus independently with the
same codec, so neither depends on the other. A test needs the codec directly only to build or inspect CA patterns, for example
when writing directed stimulus for a DUT without the UVC controller.

Encoding and Decoding
---------------------

A codec is built for a generation, a bank organisation and, on LPDDR6, whether CA parity is
on. The agent's codec is ``agent.spec.codec``.

:any:`encode <avl_lpddr._codec.CommandCodec.encode>` takes the mnemonic and its fields by name and returns two lists: CS for each
rising edge of the command and CA for each edge. An LPDDR6 command covers four edges (two
rising, two falling); an LPDDR5X command two.

:any:`decode <avl_lpddr._codec.CommandCodec.decode>` takes the same lists and returns a :any:`DecodedCommand <avl_lpddr._codec.DecodedCommand>`, or None for a deselect or an
encoding the truth table does not contain.

.. code-block:: python

    codec = avl_lpddr.CommandCodec("lpddr6", parity=True)
    cs, ca = codec.encode("ACT1", BA=1, BG=2, R=0x1A800)
    cmd = codec.decode(cs, ca)
    assert cmd.mnemonic == "ACT1" and cmd.parity_ok

``codec.mnemonics`` lists the commands of the truth table, and ``codec.fields_of(mnemonic)``
the fields of one command with their widths.

Pins that the truth table leaves free (V or X) are driven 0 by default. ``fill="one"`` or
``fill="random"`` drives them otherwise, which is a simple way to check that a memory DUT
ignores them.

Example
-------

The lpddr-codec example encodes every command of both truth tables with random fields and
decodes it back, checks that no two truth-table rows can match the same CA pattern, and
shows LPDDR6 CA parity catching a flipped bit:

.. literalinclude:: ../../../examples/lpddr/lpddr-codec/cocotb/example.py
    :language: python
    :pyobject: parity
