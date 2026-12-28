"""Synthetic format controls, not electric-demand forecasting accuracy evidence."""
from datetime import datetime, timedelta
from zipfile import ZipFile

import pytest

from scripts import genesis_household_transfer_prepare as prepare


def _fixture(tmp_path, monkeypatch, duplicate=False):
    start = datetime(2007,1,1)
    for key, hours in (("START",0),("DEV_END",1),("CAL_END",2),("END",3)):
        monkeypatch.setattr(prepare,key,start+timedelta(hours=hours))
    columns="Date;Time;Global_active_power;Global_reactive_power;Voltage;Global_intensity;Sub_metering_1;Sub_metering_2;Sub_metering_3"
    rows=[columns]
    for minute in range(180):
        stamp=start+timedelta(minutes=minute)
        if duplicate and minute==90:
            stamp-=timedelta(minutes=1)
        hour, local = divmod(minute,60)
        value=str(hour+1) if local < [60,44,45][hour] else "?"
        rows.append(f"{stamp:%d/%m/%Y};{stamp:%H:%M:%S};{value};0;0;0;0;0;0")
    path=tmp_path/"test.zip"
    with ZipFile(path,"w") as z:
        z.writestr(prepare.NAME,"\n".join(rows)+"\n")
    return path


def test_hour_grid_missingness_and_frozen_clock_splits(tmp_path,monkeypatch):
    data, provenance=prepare.prepare(_fixture(tmp_path,monkeypatch))
    assert data["series"]==[1.0,None,3.0]
    assert data["dev_end"]==1 and data["calibration_end"]==2
    assert provenance["valid_minute_counts"]==[60,44,45]
    assert provenance["observed_hours"]==[1,0,1]


def test_duplicate_calendar_minute_rejected(tmp_path,monkeypatch):
    with pytest.raises(ValueError,match="non-increasing"):
        prepare.prepare(_fixture(tmp_path,monkeypatch,duplicate=True))
