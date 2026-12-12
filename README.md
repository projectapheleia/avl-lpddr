# AVL-LPDDR - Apheleia Verification Library LPDDR Verification Component

AVL-LPDDR is a verification component (UVC) for the JEDEC LPDDR memory interfaces,
written in Python on [AVL](https://github.com/projectapheleia/avl) and
[cocotb](https://docs.cocotb.org/).

Only two generations are currently supported: **LPDDR6** (JESD209-6) and **LPDDR5X**
(JESD209-5C). Earlier generations (LPDDR5, LPDDR4 and older) are not supported.

One library serves both generations: everything that differs between them (command
encoding, bus widths, latencies, timing, mode registers) comes from tables taken from
the standards, selected by the interface's `GENERATION` parameter.

Its first purpose is the simplest integration of an LPDDR design at the pins: connect a
controller or a memory to one interface and check that it works:

| Device under test | UVC role | What the UVC does |
|---|---|---|
| LPDDR controller (+PHY) | `has_memory` | Acts as the LPDDR device: decodes commands, stores write data, returns read and MRR data at RL |
| LPDDR memory model | `has_controller` | Acts as the controller: generates CK/WCK, issues legal command sequences, writes and reads back |
| Either | `has_monitor` (+ checker, scoreboard) | Passively decodes the bus, checks protocol and AC timing against the standard, checks read data |

## Status

Alpha (0.1.0). Working for both supported generations (LPDDR6 and LPDDR5X): command encode/decode (with LPDDR6 CA
parity), controller and memory drivers, monitor, protocol and timing checker with JEDEC
references, data scoreboard, pin-level data path including interleaved long bursts, full
initialisation and power-down. See `CHANGELOG.md` for what is not yet modelled.

## Quick start

```bash
source avl-lpddr.sh          # creates .venv, installs avl-lpddr in editable mode
cd examples
make sim                     # runs every example with Verilator
```

A testbench instantiates `lpddr_if` (from `avl-lpddr-get-verilog`), connects it to the DUT,
and configures an `avl_lpddr.Agent` through Factory variables:

```python
avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
avl.Factory.set_variable("*.agent.cfg.has_memory", True)   # DUT is a controller
avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
```

## Layout

```
avl_lpddr/              the library (flat, private modules re-exported by __init__)
  _lpddr6_*.py          LPDDR6 tables: commands, timing, speed bins, mode registers, rules
  _lpddr5x_*.py         LPDDR5X tables
  rtl/avl_lpddr.sv      lpddr_if interface
examples/               one directory per feature, each a runnable cocotb test
doc/                    Sphinx documentation
```

The JEDEC standards are licensed documents and are not part of this repository. Table
entries carry the clause or table number they were taken from.
