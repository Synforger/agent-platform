"""Read the machine's free memory and its memory-pressure level without starting a process.

Called by heavy_run.py. A process started to read them (`sysctl`, `vm_stat`) can itself wait a long time, or time out,
on a machine that is out of memory, which is when the reading matters; so this asks the kernel through `ctypes`
(`sysctlbyname` for the level, `host_statistics64` for the pages) and starts nothing.

`HEAVY_RUN_MEMORY_FILE` names a JSON file `{"free_gb": <number>, "level": <1, 2 or 4>}` that is read instead, so a
test can set the reading before and while a run waits. A reading that cannot be had is None.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
from pathlib import Path
from typing import NamedTuple

OVERRIDE_VARIABLE = "HEAVY_RUN_MEMORY_FILE"
PRESSURE_LEVEL_NAME = b"kern.memorystatus_vm_pressure_level"
#: `host_statistics64` flavor that returns `vm_statistics64`.
HOST_VM_INFO64 = 4
BYTES_PER_GB = 2**30
SUCCESS = 0


class MemoryReading(NamedTuple):
    """The memory a run can use now: free and inactive pages in GB, and the pressure level (1, 2 or 4)."""

    free_gb: float
    level: int


class _VmStatistics64(ctypes.Structure):
    """The kernel's `vm_statistics64`, in the order of `<mach/vm_statistics.h>`."""

    _fields_ = [
        ("free_count", ctypes.c_uint32), ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32), ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64), ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64), ("pageouts", ctypes.c_uint64), ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64), ("lookups", ctypes.c_uint64), ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64), ("purgeable_count", ctypes.c_uint32), ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64), ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64), ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32), ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32), ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


def read_memory() -> MemoryReading | None:
    """The memory now: from the file `HEAVY_RUN_MEMORY_FILE` names when it is set, else from the kernel."""
    override = os.environ.get(OVERRIDE_VARIABLE)
    return _read_file(Path(override)) if override else _read_kernel()


def _read_file(path: Path) -> MemoryReading | None:
    """The reading a test wrote; None when the file is missing or of another shape."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        return MemoryReading(float(document["free_gb"]), int(document["level"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _read_kernel() -> MemoryReading | None:
    """The reading of this macOS machine; None where the kernel does not answer or this is not macOS."""
    try:
        libsystem = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        level = _read_level(libsystem)
        free_gb = _read_free_gb(libsystem)
    except (OSError, AttributeError, TypeError):
        return None
    return None if level is None or free_gb is None else MemoryReading(free_gb, level)


def _read_level(libsystem: ctypes.CDLL) -> int | None:
    """The kernel's memory-pressure level, or None when `sysctlbyname` fails."""
    level = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(level))
    failed = libsystem.sysctlbyname(PRESSURE_LEVEL_NAME, ctypes.byref(level), ctypes.byref(size), None, 0)
    return None if failed else level.value


def _read_free_gb(libsystem: ctypes.CDLL) -> float | None:
    """The free and inactive pages in GB. The kernel's `free_count` already holds the speculative pages, so they are
    not added again. None when the host statistics cannot be read."""
    libsystem.mach_host_self.restype = ctypes.c_uint32
    host = ctypes.c_uint32(libsystem.mach_host_self())
    statistics = _VmStatistics64()
    count = ctypes.c_uint32(ctypes.sizeof(statistics) // ctypes.sizeof(ctypes.c_uint32))
    page_size = ctypes.c_size_t(0)
    if libsystem.host_statistics64(host, HOST_VM_INFO64, ctypes.byref(statistics), ctypes.byref(count)) != SUCCESS:
        return None
    if libsystem.host_page_size(host, ctypes.byref(page_size)) != SUCCESS:
        return None
    pages = statistics.free_count + statistics.inactive_count
    return float(pages * page_size.value / BYTES_PER_GB)
