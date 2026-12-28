"""Local FILE options contract; no engine or real SQL writes."""

from importlib.util import find_spec
from unittest.mock import patch

import pytest

GUID = "dae45032-9914-43aa-839f-f4a6d051baff"


def test_loader():
    assert find_spec("saltext.mssql.modules.win_mssql_audit_options_mod")
    from saltext.mssql.modules import win_mssql_audit_options_mod as api

    with patch.object(api, "is_windows", return_value=True):
        assert api.__virtual__() == "win_mssql_audit_options"
    with patch.object(api, "is_windows", return_value=False):
        assert api.__virtual__()[0] is False


@pytest.fixture
def catalog():
    from saltext.mssql.modules import win_mssql_audit_options_mod as api

    row = dict(name="Trail", guid=GUID.upper(), audit_id=17, major=15, engine=2,
               edition="Standard Edition (64-bit)", is_admin=1, destination="FILE",
               enabled=False, runtime="NOT_STARTED", target="C:\\Logs\\", queue_delay=1000,
               on_failure="CONTINUE", max_size_mb=0, max_rollover_files=0, max_files=0,
               reserve_disk_space=False, predicate=None)
    with patch.object(api, "__pillar__", {}, create=True), patch.object(api, "connect", create=True) as conn:
        cursor = conn.return_value.cursor.return_value
        cursor.description = [(key,) for key in row]
        cursor.__iter__.side_effect = lambda: iter([tuple(row.values())])
        cursor.nextset.return_value = False
        yield api, row, cursor


def test_read_disabled_file(catalog):
    api, row, cursor = catalog
    result = api.info("Trail", instance_name="DEV")
    assert result["result"] is True, result
    assert result["item"]["state"]["guid"] == GUID
    assert result["item"]["state"]["max_size_mb"] == 0
    assert result["item"]["state"]["queue_delay"] == 1000
    api.connect.assert_called_once_with("DEV", {}, 15, "master")
    sql, params = cursor.execute.call_args.args
    assert "sys.server_file_audits" in sql and params == ("Trail",)


@pytest.mark.parametrize("bad", [
    dict(major=13), dict(major=None), dict(is_admin=0), dict(engine=4), dict(edition="Web"),
    dict(edition="Unrecognized"), dict(edition="Enterprise Evaluation Edition"),
    dict(destination="APPLICATION LOG"), dict(destination="SECURITY LOG"), dict(destination=None),
    dict(name="trail"), dict(runtime="STARTED"), dict(enabled=True), dict(enabled=None),
    dict(on_failure="SHUTDOWN"), dict(on_failure="FAIL_OPERATION"), dict(max_files=3),
    dict(queue_delay=0), dict(max_size_mb=None), dict(reserve_disk_space=True),
    dict(predicate="sensitive"), dict(target="//private/share"), dict(target="C:/../private"),
])
def test_unsupported_catalog(catalog, bad):
    api, row, cursor = catalog
    row.update(bad)
    result = api.info("Trail")
    assert result["result"] is False
    assert "sensitive" not in str(result) and "private" not in str(result)
    assert cursor.execute.call_count == 1
    refused = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert refused["result"] is False and not writes(cursor)
    assert "sensitive" not in str(refused) and "private" not in str(refused)


def writes(cursor):
    return [call.args[0] for call in cursor.execute.call_args_list
            if not call.args[0].lstrip().startswith("SELECT")]


def test_queue_lifecycle(catalog):
    api, row, cursor = catalog
    request = dict(name="Trail", guid=GUID, settings=dict(queue_delay=2000), allow_change=True)
    preview = api.manage(**request, test=True)
    assert preview["status"] == "planned" and preview["plan"] == {
        "queue_delay": {"old": 1000, "new": 2000}}
    assert not writes(cursor)

    def apply(sql, *args):
        if sql.startswith("ALTER"):
            row["queue_delay"] = 2000

    cursor.execute.side_effect = apply
    result = api.manage(**request, confirm=True)
    assert result["result"] is True and result["changes"] == preview["plan"]
    assert cursor.execute.call_count == 5  # preview, plan, pre-write guard, ALTER, readback
    for test in (False, True):
        repeat = api.manage(**request, test=test, confirm=not test)
        assert repeat["result"] is True and repeat["changes"] == {}
    assert writes(cursor) == ["ALTER SERVER AUDIT [Trail] WITH (QUEUE_DELAY = 2000)"]


def test_file_and_queue(catalog):
    api, row, cursor = catalog
    request = dict(name="Trail", guid=GUID, settings=dict(max_size_mb=128, max_rollover_files=8,
                   on_failure="CONTINUE", queue_delay=3000), allow_change=True)
    preview = api.manage(**request, test=True)
    assert preview["status"] == "planned" and not writes(cursor)

    def apply(sql, *args):
        if sql.startswith("ALTER"):
            row.update(queue_delay=3000, max_size_mb=128, max_rollover_files=8)

    cursor.execute.side_effect = apply
    result = api.manage(**request, confirm=True)
    assert result["result"] is True and result["changes"] == preview["plan"]
    assert api.manage(**request, confirm=True)["changes"] == {}
    assert writes(cursor) == ["ALTER SERVER AUDIT [Trail] TO FILE (MAXSIZE = 128 MB, "
                              "MAX_ROLLOVER_FILES = 8) WITH (QUEUE_DELAY = 3000)"]


def test_numeric_filter_lifecycle(catalog):
    api, row, cursor = catalog
    request = dict(name="Trail", guid=GUID, settings=dict(filter_event_id=27), allow_change=True)
    assert api.manage(**request, test=True)["status"] == "planned"
    assert not writes(cursor)

    def apply(sql, *args):
        if sql.startswith("ALTER"):
            row["predicate"] = None if "REMOVE" in sql else "([user_defined_event_id]=(27))"

    cursor.execute.side_effect = apply
    assert api.manage(**request, confirm=True)["result"] is True
    assert api.manage(**request, confirm=True)["changes"] == {}
    request["settings"].pop("filter_event_id")
    assert api.manage(**request, remove_filter=True, confirm=True)["result"] is True
    assert api.manage(**request, remove_filter=True, confirm=True)["changes"] == {}
    assert writes(cursor) == ["ALTER SERVER AUDIT [Trail] WHERE user_defined_event_id = 27",
                              "ALTER SERVER AUDIT [Trail] REMOVE WHERE"]


def test_state(catalog):
    api, row, cursor = catalog
    assert find_spec("saltext.mssql.states.win_mssql_audit_options_mod")
    from saltext.mssql.states import win_mssql_audit_options_mod as state

    salt, opts = {}, {"test": True}
    with patch.object(state, "__salt__", salt, create=True), patch.object(
            state, "__opts__", opts, create=True):
        assert state.__virtual__()[0] is False
        salt["win_mssql_audit_options.manage"] = api.manage
        assert state.__virtual__() == "win_mssql_audit_options"
        args = dict(name="Trail", guid=GUID, settings=dict(queue_delay=2100), allow_change=True)
        preview = state.managed(**args)
        assert preview["result"] is None and not writes(cursor)
        opts["test"] = False

        def apply(sql, *params):
            if sql.startswith("ALTER"):
                row["queue_delay"] = 2100

        cursor.execute.side_effect = apply
        assert state.managed(**args)["changes"] == preview["changes"]
        assert state.managed(**args)["changes"] == {}
        assert len(writes(cursor)) == 1


@pytest.mark.parametrize("override", [
    dict(queue_delay=0), dict(queue_delay=True), dict(queue_delay=1000.5), dict(queue_delay=999),
    dict(max_size_mb="2"), dict(max_size_mb=1), dict(max_rollover_files=0),
    dict(max_rollover_files=2147483648), dict(on_failure="SHUTDOWN"),
    dict(on_failure="FAIL_OPERATION"), dict(name="Trail]; DROP"), dict(guid="invalid"),
    dict(test="False"), dict(confirm=1), dict(filter_event_id="1 OR 1=1"),
    dict(filter_event_id=32768), dict(filter_event_id=False), dict(remove_filter=1),
    dict(remove_filter=True), dict(remove_filter=True, filter_event_id=1),
])
def test_unsafe_inputs(catalog, override):
    api, row, cursor = catalog
    request = dict(name="Trail", guid=GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    for key in ("queue_delay", "max_size_mb", "max_rollover_files", "filter_event_id", "on_failure"):
        if key in override:
            request["settings"][key] = override.pop(key)
    result = api.manage(**{**request, **override})
    assert result["result"] is False
    api.connect.assert_not_called()


@pytest.mark.parametrize("override", [dict(allow_change=1), dict(allow_change="yes"),
                                      dict(allow_change=False), dict(guid="0" + GUID[1:])])
def test_missing_consent_or_wrong_identity(catalog, override):
    api, row, cursor = catalog
    request = dict(name="Trail", guid=GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert api.manage(**{**request, **override})["result"] is False
    assert not writes(cursor)


@pytest.mark.parametrize("drift", [dict(), dict(queue_delay=2000, audit_id=18),
                                   dict(queue_delay=2000, enabled=True),
                                   dict(queue_delay=2000, target="D:/Other"),
                                   dict(queue_delay=2000, max_size_mb=16), "failure"])
def test_uncertain_write(catalog, drift):
    api, row, cursor = catalog

    def apply(sql, *args):
        if sql.startswith("ALTER"):
            if drift == "failure":
                row.update(queue_delay=2000)
                raise RuntimeError("sensitive")
            row.update(drift)

    cursor.execute.side_effect = apply
    result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert result["result"] is False and "sensitive" not in str(result)
    assert result["changes"] == {} and result["status"] == "uncertain"
    assert result["progress"]["attempted"] == ["alter"]
    assert len(writes(cursor)) == 1


@pytest.mark.parametrize("bad", [dict(audit_id=None), dict(audit_id=0),
                                 dict(edition="Developer Edition", engine=2),
                                 dict(major=999), dict(guid="0" * 32)])
def test_invalid_identity(catalog, bad):
    api, row, cursor = catalog
    row.update(bad)
    assert api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)[
        "result"] is False
    assert not writes(cursor)


def test_catalog_read_failure(catalog):
    api, row, cursor = catalog
    cursor.execute.side_effect = RuntimeError("sensitive")
    result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert result["result"] is False and "sensitive" not in str(result)
    assert not writes(cursor)


def test_missing_or_ambiguous_audit(catalog):
    api, row, cursor = catalog
    for records in ([], [tuple(row.values())] * 2):
        cursor.__iter__.side_effect = lambda: iter(records)
        result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
        assert result["result"] is False and not writes(cursor)


def test_public_examples(catalog):
    from pathlib import Path

    import salt.utils.yaml

    from saltext.mssql.states import win_mssql_audit_options_mod as state

    api, row, cursor = catalog
    for function in (api.info, api.manage):
        assert ".. code-block:: bash" in function.__doc__
        assert f"salt-call --local win_mssql_audit_options.{function.__name__} " in function.__doc__
    assert "test=True" in api.manage.__doc__
    doc = Path(__file__).resolve().parents[3] / "docs/topics/audit-options.md"
    example = doc.read_text(encoding="utf-8").split("```yaml")[1].split("```")[0]
    sections = [example, state.managed.__doc__.split(".. code-block:: yaml")[1]]
    with patch.object(state, "__salt__", {"win_mssql_audit_options.manage": api.manage},
                      create=True), patch.object(state, "__opts__", {"test": True}, create=True):
        for section in sections:
            entries = salt.utils.yaml.safe_load(section)["Trail"]["win_mssql_audit_options.managed"]
            args = {k: v for entry in entries for k, v in entry.items()}
            assert state.managed("Trail", **args)["result"] is None
    assert not writes(cursor)


@pytest.mark.parametrize("drift", [dict(audit_id=18), dict(guid="0" + GUID[1:]),
                                   dict(queue_delay=3000), dict(enabled=True),
                                   dict(predicate="([user_defined_event_id]=(42))"), "failure"])
def test_revalidate_before_named_alter(catalog, drift):
    api, row, cursor = catalog

    def records():
        if cursor.execute.call_count > 1:
            if drift == "failure":
                raise RuntimeError("sensitive")
            row.update(drift)
        return iter([tuple(row.values())])

    cursor.__iter__.side_effect = records
    result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert result["result"] is False and "sensitive" not in str(result)
    assert not writes(cursor)


def test_close_failure_preserves_uncertain_write(catalog):
    api, row, cursor = catalog
    api.connect.return_value.close.side_effect = RuntimeError("private")
    result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert result["result"] is False and "private" not in str(result)
    assert len(writes(cursor)) == 1
    assert result["changes"] == {} and result["status"] == "uncertain"
    assert result["progress"]["attempted"] == ["alter"]


def test_options_settings(catalog):
    api, row, cursor = catalog
    settings = api.info("Trail")["item"]["settings"]
    assert settings == {"queue_delay": 1000}
    assert api.manage("Trail", GUID, test=True, settings=settings)["status"] == "noop"
    result = api.manage("Trail", GUID, settings=dict(queue_delay=2000), allow_change=True, confirm=True)
    assert result["progress"]["attempted"] == ["alter"]
    assert result["progress"]["verified"] == []
