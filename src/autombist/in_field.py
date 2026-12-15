"""The contents-preserving test's numbers (``in_field: true``, rtl/march_field.sv):
its flip patterns and how long it holds the memory.

This module uses only the standard library.
"""

from __future__ import annotations


def field_patterns(data_width: int) -> int:
    """How many flip patterns there are for a word: 0 inverts the whole word, then
    a pair for each bit of a bit's index (bits with it clear, bits with it set)."""
    return 2 * (data_width - 1).bit_length() + 1


def pattern_bits(data_width: int) -> int:
    """The width of ``field_pattern``."""
    return max(1, (field_patterns(data_width) - 1).bit_length())


def field_cycles(addr_width: int, read_latency: int) -> int:
    """The clk cycles ``field_busy`` is high in a run that is not stopped: 13
    reads a word in each of the two passes, 8 writes a word in the second, and
    one cycle to compare."""
    return (1 << addr_width) * (2 * 13 * (read_latency + 2) + 8) + 1


def stop_cycles(addr_width: int, read_latency: int) -> int:
    """The most clk cycles from ``field_stop`` to ``field_busy`` falling: the word
    under test is finished, then every word may need one read and one write."""
    return 3 * (read_latency + 2) + 2 + (1 << addr_width) * (read_latency + 3) + 1
