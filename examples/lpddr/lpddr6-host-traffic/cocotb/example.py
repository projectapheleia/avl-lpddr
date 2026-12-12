# Copyright 2026 Apheleia
#
# Description:
# Host traffic and performance figures. A HostAdapter maps byte addresses to rank, bank, row
# and column (row:rank:bank:col) and issues 160 random host reads and writes of one or two
# bursts through the controller sequence, with open-page-first reordering. Each request is
# told to the scoreboard as a host intent, so every write and read on the bus is checked
# against what the host asked for; each read is also compared with what the host last wrote.
# Accesses favour a few hot rows, so both page hits and conflicts occur.
#
# The adapter also checks each host response (responses=True): read data against what the
# host last wrote, and the status against the memory model's array faults. Two cases fail on
# purpose: a read of a burst holding an uncorrectable array error comes back with status "ok"
# (the host should see an error; expected_errors=1, and the scoreboard expects the corrupted
# bus data), and on a second adapter two responses with one id return out of order and one
# returns the wrong data.
#
# The Performance component (cfg.has_perf) reports bandwidth, data-bus utilisation, latency,
# page hits, refresh overhead and turnarounds, and writes them as JSON and CSV. The same
# figures are computed again from the trace file (avl-lpddr-trace --perf does this), and the
# burst and page counts must agree.

import csv
import json
import random

import avl
import avl_lpddr
import cocotb
from avl_lpddr import AddressMap, HostAdapter, HostRequest

N = 160


class HostSequence(avl_lpddr.ControllerSequence):
    env = None

    async def body(self) -> None:
        await self.power_up()
        amap = AddressMap(self.spec, ranks=2, order=("col", "bank", "rank", "row"))
        host = HostAdapter(self.env.agent.scoreboard, amap, self, policy="open_page", responses=True,
                           mdrv=self.env.agent.mdrv, expected_errors=1)
        rnd = random.Random(7)
        bb = amap.burst_bytes
        hot = [amap.encode(r, b, row, 0) for r in (0, 1) for b, row in ((0, 0x10), (0, 0x11), (5, 0x20), (9, 0x30))]
        written: dict[int, bytes] = {}
        reqs = []
        for i in range(N):
            base = rnd.choice(hot) + rnd.randrange(0, 8) * bb
            n = rnd.choice((1, 1, 2))
            if written and rnd.random() < 0.45:
                addr = rnd.choice(sorted(written))
                reqs.append(host.submit(HostRequest("read", addr, length=bb, id=i)))
            else:
                data = bytes(rnd.randrange(256) for _ in range(n * bb))
                reqs.append(host.submit(HostRequest("write", base, data=data, id=i)))
                for k in range(n):
                    written[base + k * bb] = data[k * bb:(k + 1) * bb]
            if len(host.queue) >= 6:
                await host.run()
        await host.run()
        # Each read returned what the host had written there when the read was issued
        model: dict[int, bytes] = {}
        for r in host.completed:
            if r.kind == "write":
                for k in range(len(r.data) // bb):
                    model[r.addr + k * bb] = r.data[k * bb:(k + 1) * bb]
            else:
                assert r.rdata == model[r.addr], f"read {r.id} at {r.addr:#x}"
        assert host.issued["read"] + host.issued["write"] == N
        assert host.issued["reordered"] > 0, "open_page reordered nothing"
        assert host.answered == N and not host.errors, host.errors

        # An uncorrectable array error: the bus carries corrupted data and the controller (here
        # the sequence, which reports no ECC status) answers "ok" where the host needs "error"
        bad = hot[0] + 9 * bb
        host.submit(HostRequest("write", bad, data=bytes(range(bb)), id=900))
        await host.run()
        await self.idle(60)  # the write's data lands (a landing write clears a fault)
        rank, bank, row, col = amap.decode(bad)
        self.env.agent.mdrv.inject_array_error(rank, bank, row, col, [3, 7])
        host.submit(HostRequest("read", bad, length=bb, id=901))
        await host.run()
        assert len(host.errors) == 1 and "status 'ok'" in host.errors[0], host.errors

        # Ordering and data on the host side, checked without a bus: two reads with one id
        side = HostAdapter(None, amap, responses=True)
        a, b = hot[1], hot[1] + bb
        side.expect(HostRequest("write", a, data=bytes([1]) * bb, id=5))
        side.expect(HostRequest("write", b, data=bytes([2]) * bb, id=5))
        side.expect(HostRequest("read", a, length=bb, id=5))
        side.expect(HostRequest("read", b, length=bb, id=5))
        side.response(5, a)
        side.response(5, b)                                   # the writes, in order
        side.response(5, b, bytes([2]) * bb)                  # the second read first: out of order
        side.response(5, a, bytes([3]) * bb)                  # and the first one's data is wrong
        assert len(side.errors) == 2, side.errors
        assert "request order" in side.errors[0] and "other data" in side.errors[1], side.errors
        await self.pre()
        await self.idle(400)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        HostSequence.env = self

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(800, units="us"))
        self.drop_objection()

    async def report_phase(self):
        live = self.agent.perf.stats.summary()
        assert live["bursts"]["read"] > 0 and live["bursts"]["write"] > 0, live["bursts"]
        assert live["page"]["hit"] > 0 and live["page"]["conflict"] > 0, live["page"]
        assert live["maintenance"]["commands"].get("REFab", 0) > 0, "no refresh in the run"
        with open("env.agent.perf.json") as f:
            assert json.load(f)["bursts"] == live["bursts"]
        # The trace gives the same counts
        with open(self.agent.trace.tracefile, newline="") as f:
            again = avl_lpddr.stats_from_trace(list(csv.DictReader(f))).summary()
        assert again["bursts"] == live["bursts"], (again["bursts"], live["bursts"])
        assert again["page"] == live["page"], (again["page"], live["page"])


@cocotb.test
async def test(dut):
    """LPDDR6 host traffic through HostAdapter, with performance figures"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.has_perf", True)
    avl.Factory.set_variable("*.agent.cfg.has_trace", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tREFI": 1200})  # refreshes within the run
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 1)  # the uncorrectable read
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, HostSequence)

    e = example_env("env", None)
    await e.start()
