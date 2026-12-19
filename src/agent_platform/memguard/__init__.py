"""The memory guard: stops the newest heavy bundles while the machine's memory is short, and lets them go on after."""
from agent_platform.memguard._memory_guard import MemoryGuard

__all__ = ["MemoryGuard"]
