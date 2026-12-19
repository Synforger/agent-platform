"""How short of memory the machine is, read straight from the kernel with no process started.

Called by memory_guard.py every few seconds. `sysctlbyname` gives the memory pressure level (the one Activity Monitor
shows: 1 normal, 2 warning, 4 critical) and the page counts that make up the memory the system can hand out without
pushing anything to swap. On another system nothing is read.
"""
import ctypes
import ctypes.util
import resource
import sys
from dataclasses import dataclass
from functools import lru_cache

PRESSURE_LEVEL_NAME = b"kern.memorystatus_vm_pressure_level"
# The pages the system can hand out at once or by dropping a copy it can read back: free and speculative ones, ones
# the app marked purgeable, and the file-backed ones.
AVAILABLE_PAGE_NAMES = (b"vm.page_free_count", b"vm.page_speculative_count", b"vm.page_purgeable_count",
                        b"vm.page_pageable_external_count")
# The largest value a sysctl here returns is 8 bytes.
VALUE_BYTES = 8


@dataclass(frozen=True)
class MemoryReading:
    """What one look at the memory found: the pressure level and the bytes the system can hand out."""

    pressure_level: int
    available_bytes: int


def read() -> MemoryReading | None:
    """The memory now, or None when it cannot be read (another system, or a name the kernel does not know)."""
    if sys.platform != "darwin":
        return None
    level = _sysctl_int(PRESSURE_LEVEL_NAME)
    pages = [_sysctl_int(name) for name in AVAILABLE_PAGE_NAMES]
    if level is None or any(count is None for count in pages):
        return None
    return MemoryReading(pressure_level=level, available_bytes=sum(pages) * resource.getpagesize())


@lru_cache(maxsize=1)
def _libc() -> ctypes.CDLL:
    """The C library, opened once."""
    return ctypes.CDLL(ctypes.util.find_library("c"))


def _sysctl_int(name: bytes) -> int | None:
    """The integer a sysctl holds, or None when the call fails."""
    buffer = ctypes.create_string_buffer(VALUE_BYTES)
    size = ctypes.c_size_t(VALUE_BYTES)
    if _libc().sysctlbyname(name, buffer, ctypes.byref(size), None, 0) != 0:
        return None
    return int.from_bytes(buffer.raw[:size.value], sys.byteorder)
