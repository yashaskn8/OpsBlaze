"""Local synthetic ZIP/CSV and parquet fixtures; no source data or network."""
from dataclasses import dataclass
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq

from scripts import genesis29_enriched_acquire as acquire
from scripts import genesis29_enriched_survival as survival

DAY="2024-02-01"
URL=acquire.source_url(DAY)
HEADER="date,serial_number,model,capacity_bytes,failure\n"


@dataclass(frozen=True)
class Fixture:
    archive: bytes
    item: tuple


def fixture(csv_text):
    b=io.BytesIO()
    name=DAY+".csv"
    with zipfile.ZipFile(b,"w",compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(name,csv_text)
        m=z.getinfo(name)
        item=(m.filename,m.CRC,m.compress_size,m.file_size,m.header_offset)
    return Fixture(b.getvalue(),item)


def project(where,contents):
    f=fixture(contents)
    with patch.object(acquire,"http",side_effect=lambda url,offset,count:(f.archive[offset:offset+count],len(f.archive))):
        acquire.project_day((where,URL,DAY,f.item,None))


def corrupt_cache(where,field,values):
    p=where/(DAY+".parquet")
    m=where/(DAY+".json")
    t=pq.read_table(p)
    t=t.set_column(t.schema.get_field_index(field),field,pa.array(values,type=t[field].type))
    pq.write_table(t,p)
    meta=json.loads(m.read_text());meta["parquet_sha256"]=acquire.hashfile(p)
    if field=="failure":
        meta["failures"]=sum(v for v in values if v is not None)
    m.write_text(json.dumps(meta))


class SourceTests(unittest.TestCase):
    def test_valid_csv_to_parquet_passes_and_optional_smart_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            where=Path(folder)
            project(where,HEADER+DAY+",synthetic-a,model-x,1000000000,0\n"+DAY+",synthetic-b,model-y,-1,1\n")
            t=pq.read_table(where/(DAY+".parquet"))
            self.assertEqual(t["failure"].to_pylist(),[0,1])
            self.assertEqual(t["capacity_gb"].to_pylist(),[1,-1])
            for k in (*acquire.KEEP_SMART,*acquire.EXTRA):
                self.assertEqual(t[k].to_pylist(),[-1,-1])
            p=survival.panel(where,DAY,1,1)
            self.assertEqual(sorted(p["failure"].tolist()),[0,1])
            self.assertEqual(len(p["failure"]),2)

    def test_corrupt_csv_rejected_before_publishing_cache(self):
        cases=(
            HEADER+DAY+",a,m,1000000000,2\n"+DAY+",b,m,1000000000,-1\n",
            HEADER+DAY+",a,m,1000000000,\n"+DAY+",b,m,1000000000,1\n",
            "date,serial_number,model,capacity_bytes\n"+DAY+",a,m,1000000000\n",
            "date,model,capacity_bytes,failure\n"+DAY+",m,1000000000,0\n",
            "date,serial_number,capacity_bytes,failure\n"+DAY+",a,1000000000,0\n",
            "date,serial_number,model,failure\n"+DAY+",a,m,0\n",
            HEADER+DAY+", ,m,1000000000,0\n",
            HEADER+DAY+",a, ,1000000000,0\n",
            HEADER+DAY+",a,m,,0\n",
            HEADER+DAY+",a,m,1000000000,0\n"+"2024-02-02,b,m,1000000000,1\n",
        )
        for contents in cases:
            with self.subTest(contents=contents),tempfile.TemporaryDirectory() as folder:
                where=Path(folder)
                with self.assertRaises((ValueError,pa.ArrowInvalid)):
                    project(where,contents)
                self.assertFalse((where/(DAY+".parquet")).exists())
                self.assertFalse((where/(DAY+".json")).exists())

    def test_hash_consistent_invalid_parquets_rejected(self):
        # A valid content hash and count do not prove semantic labels.
        for field,values in (("failure",[2,-1]),("failure",[None,1]),
                ("serial_number",[None,"b"]),("serial_number",[" ","b"]),
                ("model",["m",""]), ("date",[DAY,None]),("capacity_gb",[None,1])):
            with self.subTest(field=field,values=values),tempfile.TemporaryDirectory() as folder:
                where=Path(folder)
                project(where,HEADER+DAY+",a,m,1000000000,0\n"+DAY+",b,m,1000000000,1\n")
                corrupt_cache(where,field,values)
                with self.assertRaises(ValueError):
                    survival.panel(where,DAY,1,1)


if __name__=="__main__":
    unittest.main()
