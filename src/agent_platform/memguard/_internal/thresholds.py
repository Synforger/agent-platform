"""When the memory is short enough to stop a heavy bundle, and calm enough to let one go on.

Called by memory_guard.py. A judgement on one reading, nothing else: no file, process or clock is touched.
"""
from agent_platform.memguard._internal.memory_reading import MemoryReading

BYTES_PER_GB = 1024 ** 3
# kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical.
NORMAL_LEVEL = 1
CRITICAL_LEVEL = 4
STOP_AVAILABLE_BYTES = 1 * BYTES_PER_GB
RESUME_AVAILABLE_BYTES = 2 * BYTES_PER_GB


def stop_reason(reading: MemoryReading) -> str | None:
    """Why a bundle should be stopped now, or None when the memory is not that short."""
    if reading.pressure_level >= CRITICAL_LEVEL:
        return f"pressure level {reading.pressure_level}"
    if reading.available_bytes < STOP_AVAILABLE_BYTES:
        return f"available {_megabytes(reading.available_bytes)} MB, under {STOP_AVAILABLE_BYTES // 1024 ** 2} MB"
    return None


def resume_reason(reading: MemoryReading) -> str | None:
    """Why a stopped bundle may go on now, or None when the memory has not recovered."""
    if reading.pressure_level == NORMAL_LEVEL and reading.available_bytes >= RESUME_AVAILABLE_BYTES:
        return f"pressure level {reading.pressure_level}, available {_megabytes(reading.available_bytes)} MB"
    return None


def _megabytes(size_bytes: int) -> int:
    """Whole megabytes."""
    return size_bytes // 1024 ** 2
