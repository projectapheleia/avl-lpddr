# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR verification component (LPDDR6 and LPDDR5X).

"""Provide the public API of the AVL LPDDR verification component.

LPDDR6 and LPDDR5X are the only generations currently supported.

``Agent`` and ``AgentCfg`` assemble and configure active drivers and passive
verification components. The exported transaction, state, coding and timing
classes also support custom sequences and analysis components."""

from ._agent import Agent
from ._agent_cfg import AgentCfg
from ._campaign import Fault, FaultCampaign, FaultResult
from ._cdriver import ControllerDriver
from ._checker import Checker
from ._codec import CommandCodec, DecodedCommand
from ._coding import CodingMode, DataCoding, rdc_burst
from ._coverage import Coverage
from ._data import RdqsShape, rdqs_shape
from ._dfi import DfiPhy
from ._host import AddressMap, HostAdapter, HostRequest
from ._item import SequenceItem
from ._mdriver import MemoryDriver
from ._memory import Memory
from ._monitor import Monitor
from ._perf import Performance, PerfStats, stats_from_trace
from ._profile import Profile, ProfileError, load_profile
from ._refresh import RefreshTracker
from ._scoreboard import Scoreboard
from ._sequence import ControllerSequence
from ._spec import RefreshLimits, Spec
from ._state import DeviceState
from ._timing import TimingEngine
from ._trace import CheckEvent, MdrEvent, MemEvent, Trace
from ._training import TrainingFaults
from ._wck import WckSync, WckTiming, wck_timing

# Add version
__version__: str = "0.1.0"

__all__ = [
    "AddressMap",
    "Agent",
    "AgentCfg",
    "Fault",
    "FaultCampaign",
    "FaultResult",
    "HostAdapter",
    "HostRequest",
    "DfiPhy",
    "CheckEvent",
    "Checker",
    "CodingMode",
    "CommandCodec",
    "Coverage",
    "ControllerDriver",
    "ControllerSequence",
    "DataCoding",
    "DecodedCommand",
    "DeviceState",
    "MdrEvent",
    "MemEvent",
    "Memory",
    "MemoryDriver",
    "Monitor",
    "Performance",
    "PerfStats",
    "Profile",
    "ProfileError",
    "load_profile",
    "RdqsShape",
    "RefreshLimits",
    "RefreshTracker",
    "Scoreboard",
    "SequenceItem",
    "Spec",
    "TimingEngine",
    "TrainingFaults",
    "rdqs_shape",
    "Trace",
    "WckSync",
    "WckTiming",
    "rdc_burst",
    "stats_from_trace",
    "wck_timing",
]
