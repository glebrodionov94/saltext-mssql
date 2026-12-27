"""Bounded Database Mail metadata reads."""

from datetime import datetime

from saltext.mssql.utils import _database_mail as mail
from saltext.mssql.utils._connection import _local_server

_STATUSES = ("sent", "unsent", "retrying", "failed")
_COLUMNS = ("mailitem_id", "profile_id", "sent_account_id", "sent_status",
            "send_request_date", "sent_date")


def validate(instance_name, hours, limit, status):
    _local_server(instance_name)
    if type(hours) is not int or not 1 <= hours <= 168:
        raise ValueError("Invalid hours")
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("Invalid limit")
    if status is not None and (type(status) is not str or status not in _STATUSES):
        raise ValueError("Invalid status")


def read(conn, hours, limit, status):
    sql = """SELECT TOP (?) mailitem_id, profile_id, sent_account_id, sent_status,
                    send_request_date, sent_date FROM dbo.sysmail_allitems
             WHERE send_request_date BETWEEN DATEADD(hour, ?, GETDATE()) AND GETDATE()"""
    params = (limit + 1, -hours)
    if status is not None:
        sql += " AND sent_status = ?"
        params += (status,)
    sql += " ORDER BY send_request_date DESC, mailitem_id DESC"
    data = mail.execute_query(conn, sql, params)
    if tuple(key.lower() for key in data["columns"]) != _COLUMNS:
        raise ValueError("Invalid mail history columns")
    items = [_item(row, status) for row in data["rows"]]
    if len({item["mailitem_id"] for item in items}) != len(items):
        raise ValueError("Duplicate mail item")
    return dict(result=True, visibility="all", items=items[:limit], truncated=len(items) > limit)


def _item(row, status):
    row = {key.lower(): value for key, value in row.items()}
    for key in ("mailitem_id", "profile_id", "sent_account_id"):
        value = row[key]
        if key == "sent_account_id" and value is None:
            continue
        if type(value) is not int or not 1 <= value <= 2147483647:
            raise ValueError("Invalid mail identifier")
    state = row["sent_status"]
    if type(state) is not str or state not in _STATUSES or (status and state != status):
        raise ValueError("Invalid mail status")
    for key in ("send_request_date", "sent_date"):
        value = row[key]
        if key == "sent_date" and value is None:
            continue
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None or stamp.isoformat() != value:
            raise ValueError("Invalid mail timestamp")
    return {key: row[key] for key in _COLUMNS}
