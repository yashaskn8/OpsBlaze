"""Source-only numeric controls using synthetic compressed daily members."""

import csv
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from scripts import genesis17_backblaze_ingest as legacy
from scripts import genesis29_enriched_acquire as enriched


def daily_member(day, records):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["date", "serial_number", "model", "capacity_bytes", "failure", *legacy.KEEP_SMART])
    for serial, values in records:
        writer.writerow([day, serial, "synthetic-model", 1000000000000, 0, *values])
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(day + ".csv", text.getvalue())
        info = archive.getinfo(day + ".csv")
    raw = payload.getvalue()
    item = (info.filename, info.CRC, info.compress_size, info.file_size, info.header_offset)
    old_item = {"name": info.filename, "method": info.compress_type,
                "comp_sz": info.compress_size, "uncomp_sz": info.file_size,
                "lh_off": info.header_offset}
    return raw, item, old_item


def project(cache, day, records):
    zipped, item, _ = daily_member(day, records)

    def local_http(_url, offset, count):
        return zipped[offset:offset + count], len(zipped)

    with patch.object(enriched, "http", local_http):
        enriched.project_day((cache, enriched.source_url(day), day, item, None))


class ExactLegacyParserTests(unittest.TestCase):
    def test_signed64_boundaries_no_rounding(self):
        for v in (-(2**63), -(2**63)+1, -(2**53)-1, -1, 0, 1,
                  2**24+1, 2**32+1, 2**48-1, 2**53+1, 2**63-1):
            with self.subTest(v=v):
                self.assertEqual(legacy._parse_int_or_neg1(str(v)), v)

    def test_exact_integral_decimal_notation(self):
        expected = {"42.00": 42, "4.2e1": 42, "1_2.0": 12, "  +1e3  ": 1000,
                    "9223372036854775807.0": 2**63-1,
                    "-9223372036854775808.000": -(2**63), ".0": 0}
        for s, v in expected.items():
            self.assertEqual(legacy._parse_int_or_neg1(s), v)

    def test_invalid_nonintegral_nonfinite_outside_storage_range(self):
        for s in ("", " ", "NaN", "+inf", "-Infinity", "1e10000000",
                  "1e-10000000", "1.5", "-.5", "9007199254740993.01",
                  "9223372036854775808", "-9223372036854775809",
                  "1__2", "1_.0", "1.0_", "abc"):
            with self.subTest(s=s):
                self.assertEqual(legacy._parse_int_or_neg1(s), -1)

    def test_legacy_actual_compressed_projection_retains_all_eleven_ints(self):
        day = "2025-01-01"
        values = [0, 1, 2**24+1, 2**32+1, 2**48-1, 2**53+1, 2**63-1,
                  -(2**63)+1, 4, 5, 6]
        zipped, _, item = daily_member(day, [("fixture-a", values), ("fixture-b", [""]*11)])

        def local_range(_url, start, end, **_):
            return zipped[start:end+1]

        with patch.object(legacy, "_range_get", local_range):
            tbl, _, failures = legacy._stream_member_to_table("local-fixture", item)
        self.assertEqual(len(tbl), 2)
        self.assertEqual(failures, 0)
        for k, v in zip(legacy.KEEP_SMART, values, strict=True):
            self.assertEqual(tbl[k].type, pa.int64())
            self.assertEqual(tbl[k].to_pylist(), [v, -1])


class ActiveProjectionSourceControls(unittest.TestCase):
    def test_actual_enriched_projection_all_eleven_base_int64_values(self):
        day = "2025-01-01"
        values = [0, 1, 2**24+1, 2**32+1, 2**48-1, 2**53+1, 2**63-1,
                  -(2**63)+1, 4, 5, 6]
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            project(cache, day, [("fixture-a", values), ("fixture-b", [""]*11)])
            tbl = pq.read_table(cache/(day+".parquet"))
            self.assertTrue((cache/(day+".json")).is_file())
            for k, v in zip(legacy.KEEP_SMART, values, strict=True):
                self.assertEqual(tbl[k].type, pa.int64())
                self.assertEqual(tbl[k].to_pylist(), [v, -1])

    def test_current_base_projection_rejects_nonintegral_text(self):
        day = "2025-01-01"
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            with self.assertRaises(pa.ArrowInvalid):
                project(cache, day, [("fixture-a", ["1.5"]+[0]*10)])
            self.assertFalse((cache/(day+".parquet")).is_file())
            self.assertFalse((cache/(day+".json")).is_file())

    def test_actual_model_panel_rounds_distinct_exact_packed_source_values(self):
        # Only source-value integrity, not a new model or held evaluation.
        from scripts.genesis29_enriched_survival import panel

        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            a = [0]*11
            b = [0]*11
            a[4] = 2**32
            b[4] = 2**32+1
            project(cache, "2025-01-01", [("same-fixture", a)])
            project(cache, "2025-01-02", [("same-fixture", b)])
            exact = [pq.read_table(cache/(d+".parquet"))["smart_188_raw"][0].as_py()
                     for d in ("2025-01-01", "2025-01-02")]
            self.assertEqual(exact, [2**32, 2**32+1])
            d = panel(cache, "2025-01-01", 2, 1)
            self.assertEqual(d["raw"].dtype, np.float32)
            self.assertEqual(d["raw"][0, 4], d["raw"][1, 4])
