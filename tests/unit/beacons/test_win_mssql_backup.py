"""Unit tests for SQL Server backup and S3 metadata beacons."""
from __future__ import annotations
import saltext.mssql.beacons.win_mssql_backup_mod as backup_beacon
import saltext.mssql.beacons.win_mssql_s3_mod as s3_beacon

def test_backup_beacon_validates_thresholds():
    assert backup_beacon.validate([{"full_max_age": 3600, "log_max_age": 600}])[0]
    assert not backup_beacon.validate([{"full_max_age": "bad"}])[0]

def test_s3_beacon_uses_sql_history_only(monkeypatch):
    context = {}
    monkeypatch.setattr(s3_beacon, "__context__", context, raising=False)
    monkeypatch.setattr(s3_beacon, "__salt__", {
        "win_mssql.backup_history": lambda **kwargs: {
            "result": True,
            "backups": [{
                "backup_type": "Full",
                "backup_finish_date": "2026-12-26T10:00:00",
                "physical_device_name": "s3://minio:9000/sql-backups/erp.bak",
            }],
        }
    }, raising=False)
    events = s3_beacon.beacon([{"max_age": 3600}])
    assert len(events) == 1
    assert events[0]["status"] == "stale"
