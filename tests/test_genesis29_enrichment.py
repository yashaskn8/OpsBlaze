import csv
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow.parquet as pq
from scripts.genesis17_backblaze_ingest import KEEP_SMART

from scripts.genesis29_enriched_acquire import EXTRA, project_day
from scripts.genesis29_enriched_survival import EXTRA_DIM, N_RAW, extra_features, panel


class EnrichedSourceContract(unittest.TestCase):
    def test_real_zip_projection_preserves_base_and_explicit_missing(self):
        fields = [
            "date",
            "serial_number",
            "model",
            "capacity_bytes",
            "failure",
            *KEEP_SMART,
            *EXTRA,
        ]
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for i in range(2):
            row = {
                "date": "2025-01-01",
                "serial_number": str(i),
                "model": "synthetic",
                "capacity_bytes": "1000000000",
                "failure": "0",
            }
            row.update({k: str(100 + i) for k in KEEP_SMART})
            row.update({k: str(20 + i) for k in EXTRA})
            if i == 1:
                row[KEEP_SMART[0]] = ""
                row[EXTRA[0]] = ""
                row[EXTRA[1]] = "-3"
                row[EXTRA[2]] = "nan"
            writer.writerow(row)
        name = "data_Q1_2025/2025-01-01.csv"
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr(name, stream.getvalue())
        blob = out.getvalue()
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            i = z.getinfo(name)
            item = (name, i.CRC, i.compress_size, i.file_size, i.header_offset)
        fl, xl = struct.unpack_from("<HH", blob, item[4] + 26)
        off = item[4] + 30 + fl + xl
        sha = hashlib.sha256(blob[off : off + item[2]]).hexdigest()
        expected = {
            "member": name,
            "compressed_sha256": sha,
            "zip_crc32": item[1],
            "rows": 2,
        }

        def local_range(url, offset, count):
            return blob[offset : offset + count], len(blob)

        url = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q1_2025.zip"
        with tempfile.TemporaryDirectory() as path:
            cache = Path(path)
            with patch("scripts.genesis29_enriched_acquire.http", local_range):
                project_day((cache, url, "2025-01-01", item, expected))
                project_day((cache, url, "2025-01-01", item, expected))  # exact resume
            t = pq.read_table(cache / "2025-01-01.parquet")
            self.assertEqual(t[KEEP_SMART[0]].to_pylist(), [100, -1])
            for k in EXTRA[:3]:
                self.assertEqual(t[k].to_pylist(), [20.0, -1.0])
            self.assertEqual(t["capacity_gb"].to_pylist(), [1, 1])
            m = json.loads((cache / "2025-01-01.json").read_text())
            self.assertEqual(m["compressed_sha256"], sha)
            d = panel(cache, "2025-01-01", 1, 1)
            self.assertEqual(d["raw"].shape, (2, 11))
            self.assertEqual(d["extra"].shape, (2, len(EXTRA)))

    def test_causal_extra_features_and_normalized_direction(self):
        n = 18
        d = {
            "sn": np.zeros(n, np.int32),
            "day": np.arange(n, dtype=np.int16),
            "model": np.zeros(n, np.int32),
            "extra": np.zeros((n, len(EXTRA)), np.float32),
        }
        d["extra"][:, 0] = np.arange(n)
        d["extra"][:, N_RAW] = 100 - np.arange(n)
        a = extra_features(d, [10]).reshape(len(EXTRA), 8)
        self.assertEqual(EXTRA_DIM, 144)
        self.assertGreater(a[0, 2], 0)
        self.assertLess(a[N_RAW, 2], 0)
        self.assertAlmostEqual(float(a[N_RAW, 6]), 0.07, places=6)
        self.assertEqual(a[N_RAW, 7], 7)
        d["extra"][:3] = 999999
        d["extra"][11:] = 999999
        b = extra_features(d, [10]).reshape(len(EXTRA), 8)
        self.assertTrue(np.array_equal(a, b))
        d["model"][10:] = 1
        d.pop("index", None)
        c = extra_features(d, [10]).reshape(len(EXTRA), 8)
        self.assertTrue(np.all(c[:, 2:] == 0))

    def test_explicit_missing_and_calendar_break(self):
        n = 5
        d = {
            "sn": np.zeros(n, np.int32),
            "day": np.array([0, 1, 3, 4, 5], np.int16),
            "model": np.zeros(n, np.int32),
            "extra": np.ones((n, len(EXTRA)), np.float32),
        }
        d["extra"][4, 0] = -1
        a = extra_features(d, [4]).reshape(len(EXTRA), 8)
        self.assertEqual(a[0, 1], 1)
        self.assertTrue(np.all(a[0, 2:] == 0))
        self.assertEqual(a[1, 3], 1)
        self.assertEqual(a[1, 5], 0)  # day2 absent
        self.assertEqual(a[1, 7], 2)  # contiguous only days3–5

    def test_explicit_disk_riskset_split_native_parity(self):
        import sklearn
        from sklearn.ensemble import HistGradientBoostingClassifier
        from scripts.genesis29_enriched_survival import native_split

        rng = np.random.default_rng(138)
        x = rng.normal(size=(13000, 13))
        y = (x[:, 0] + 0.8 * x[:, 1] + rng.normal(size=len(x)) > 0.9).astype(np.int8)
        if sklearn.__version__ != "1.8.0":
            with self.assertRaises(ValueError):
                native_split(y)
            return
        params = {
            "max_depth": 5,
            "max_iter": 12,
            "learning_rate": 0.065,
            "l2_regularization": 5,
            "random_state": 23,
        }
        a = HistGradientBoostingClassifier(**params).fit(x, y)
        tr, va = native_split(y)
        self.assertEqual(a._random_seed, 2221777491)
        with tempfile.TemporaryDirectory() as path:
            p = Path(path)
            np.save(p / "train.npy", x[tr])
            np.save(p / "val.npy", x[va])
            t = np.load(p / "train.npy", mmap_mode="r", allow_pickle=False)
            v = np.load(p / "val.npy", mmap_mode="r", allow_pickle=False)
            b = HistGradientBoostingClassifier(**params).fit(
                np.asarray(t), y[tr], X_val=np.asarray(v), y_val=y[va]
            )
        self.assertTrue(np.array_equal(a.predict_proba(x), b.predict_proba(x)))
        self.assertTrue(np.array_equal(a.train_score_, b.train_score_))
        self.assertTrue(np.array_equal(a.validation_score_, b.validation_score_))
        self.assertEqual(a.n_iter_, b.n_iter_)
