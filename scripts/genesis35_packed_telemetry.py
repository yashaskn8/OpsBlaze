"""Lossless optional vendor-packed 48-bit observations; research only.

A caller must establish the model/firmware-specific encoding before setting
`verified_packed`. A wide integer alone does not prove a packed encoding.
Words and differences are numeric evidence, not inferred failure or wear.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class PackedTimeline:
    words: np.ndarray       # little-endian 16-bit words, -1 means unavailable
    observed: np.ndarray    # exact source/encoding admission for each sample
    changes: np.ndarray     # signed word deltas, zero when no eligible pair
    paired: np.ndarray      # preceding adjacent observed same-epoch pair
    decreased: np.ndarray   # not assumed a reset or health improvement


def packed_words(values, verified_packed):
    """Decode integer words only under explicit independently supplied scope."""
    x, verified = np.asarray(values), np.asarray(verified_packed)
    if x.ndim != 1 or x.dtype.kind not in "iu" or verified.dtype.kind != 'b' or verified.shape != x.shape:
        raise ValueError("integer observation and per-row Boolean encoding evidence required")
    admitted = verified & (x >= 0) & (x < 2**48)
    out = np.full((len(x), 3), -1, np.int32)
    u = x[admitted].astype(np.uint64, copy=False)
    for i in range(3):
        out[admitted, i] = ((u >> (16 * i)) & 65535).astype(np.int32)
    return out, admitted


def packed_timeline(values, verified_packed, epoch, day):
    """Use only immediate past observations of the same validated device epoch.

    Epoch identity is an independently established device+model+firmware
    grouping. A missing day or unverified encoding prevents a difference.
    A negative difference is retained explicitly, without inferring a reset.
    """
    words, admitted = packed_words(values, verified_packed)
    epoch, day = np.asarray(epoch), np.asarray(day)
    if (epoch.shape != admitted.shape or day.shape != admitted.shape
        or epoch.dtype.kind not in "iu" or day.dtype.kind not in "iu"
        or np.any(epoch < 0) or np.any(day < 0)
        or (len(day) and int(day.max()) >= np.iinfo(np.int64).max)):
        raise ValueError("invalid epoch/day roster")
    if np.any(epoch[1:] < epoch[:-1]) or np.any((epoch[1:] == epoch[:-1]) & (day[1:] <= day[:-1])):
        raise ValueError("epoch/calendar roster must be ordered and unique")
    day = day.astype(np.int64, copy=False)
    paired = np.zeros(len(day), bool)
    paired[1:] = admitted[1:] & admitted[:-1] & (epoch[1:] == epoch[:-1]) & (day[1:] == day[:-1]+1)
    changes = np.zeros_like(words)
    changes[1:] = np.where(paired[1:,None], words[1:] - words[:-1], 0)
    return PackedTimeline(words, admitted, changes, paired, paired[:,None] & (changes < 0))
