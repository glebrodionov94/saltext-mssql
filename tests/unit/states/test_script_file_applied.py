"""Offline SQL file state checks with a real private cache and recording provider."""

from unittest.mock import Mock, call

import pytest

from saltext.mssql.modules import win_mssql_script_mod as api
from saltext.mssql.states import win_mssql_script_mod as state

SOURCE = "salt://sql/install.sql"
SHA = "a" * 64
def report(test, sha256=SHA, batches=2):
    action = {"file": {"action": "execute", "sha256": sha256, "batches": batches}}
    return dict(result=True, sha256=sha256, batches=batches, comment="sentinel",
                status="planned" if test else "applied", batches_completed=0 if test else batches,
                changes={} if test else action, **({"plan": action} if test else {}))


OK = report(True)


@pytest.fixture
def provider(monkeypatch, tmp_path):
    execute = Mock(side_effect=lambda **kw: report(kw["test"], execute.digest))
    execute.digest = SHA
    monkeypatch.setattr(state, "__salt__", {"win_mssql_script.execute_file": execute}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"cachedir": str(tmp_path), "test": False}, raising=False)
    return execute


def test_preview_apply_repeat(provider, tmp_path):
    state.__opts__["test"] = True
    plan = state.applied("install", source=SOURCE)
    assert plan["result"] is None and not list(tmp_path.iterdir())
    state.__opts__["test"] = False
    done = state.applied("install", source=SOURCE)
    assert done["result"] is True and done["changes"] == plan["changes"]
    assert SHA in str(done["changes"]) and "sentinel" not in str(done)
    again = state.applied("install", source=SOURCE)
    assert again["result"] is True and again["changes"] == {}
    options = dict(source=SOURCE, database="master", instance_name="MSSQLSERVER",
                   timeout=300, saltenv="base", encoding="auto")
    preview = call(**options, source_hash=None, confirm=False, test=True)
    assert provider.call_args_list == [preview, preview,
                                       call(**options, source_hash=SHA, confirm=True, test=False),
                                       preview]


def test_legacy_positional_and_mode_separation(provider):
    legacy = Mock(return_value=dict(result=True, status="noop", changes={}, comment="OK"))
    state.__salt__["win_mssql_script.apply"] = legacy
    args = ("id", "db", "count", "insert", [1], [1], "DEV", 4, 20, True)
    assert state.applied(*args)["result"] is True
    legacy.assert_called_once_with(database="db", test_sql="count", set_sql="insert",
                                   test_parameters=[1], set_parameters=[1], instance_name="DEV",
                                   timeout=4, statement_timeout=20, confirm=True, test=False)
    assert state.applied(*args, source=SOURCE)["result"] is False
    assert state.applied(*args, run_on_change=True)["result"] is False
    assert state.applied("id", test_sql="count", set_sql="insert", confirm=True)["result"] is False
    assert legacy.call_count == 1
    provider.assert_not_called()


@pytest.mark.parametrize("options", [{"run_on_change": 1}, {"database": ""},
                                     {"test_parameters": []}, {"statement_timeout": 42}])
def test_invalid_file_arguments(provider, options):
    assert state.applied("id", source=SOURCE, **options)["result"] is False
    provider.assert_not_called()


def test_once_and_changed_bytes(provider):
    options = dict(source="C:/sql/bootstrap.sql", database="reports", instance_name="DEV",
                   encoding="utf-8", saltenv="qa", timeout=60, source_hash=SHA)
    assert state.applied("id", **options)["changes"]
    assert provider.call_args_list[0] == call(**options, test=True, confirm=False)
    options.pop("source_hash")
    provider.digest = "b" * 64
    assert not state.applied("id", **options)["changes"]
    state.__opts__["test"] = True
    plan = state.applied("id", run_on_change=True, **options)
    assert plan["result"] is None and plan["changes"]["sha256"]["old"] == SHA
    state.__opts__["test"] = False
    assert state.applied("id", run_on_change=True, **options)["changes"] == plan["changes"]
    assert not state.applied("id", run_on_change=True, **options)["changes"]
    assert sum(c.kwargs["confirm"] for c in provider.call_args_list) == 2
    for key in ("database", "instance_name"):
        assert state.applied("id", **{**options, key: "other"})["changes"]
    assert state.applied("other", **options)["changes"]


@pytest.mark.parametrize("failure", [RuntimeError("sentinel"), {"result": False},
                                     report(False, sha256="b" * 64), report(False, batches=1)])
def test_uncertain_write_blocks_retries(provider, tmp_path, failure):
    provider.side_effect = [OK, failure]
    result = state.applied("id", source=SOURCE)
    assert result["result"] is False and "sentinel" not in str(result)
    marker, = tmp_path.rglob("*.marker")
    assert marker.read_text() == "uncertain " + SHA
    for preview in (True, False):
        state.__opts__["test"] = preview
        assert state.applied("id", source=SOURCE, run_on_change=True)["result"] is False
    assert provider.call_count == 2


@pytest.mark.parametrize("bad", [None, dict(OK, sha256="A" * 64), dict(OK, result=1),
                                 dict(OK, batches=True), dict(OK, batches=0)])
def test_malformed_preview_cannot_write(provider, tmp_path, bad):
    provider.side_effect = [bad]
    assert state.applied("id", source=SOURCE)["result"] is False
    assert provider.call_count == 1 and provider.call_args.kwargs["test"]
    assert not list(tmp_path.rglob("*.marker"))


def test_lock_covers_preview_and_pending_marker_precedes_write(provider, tmp_path):
    observations = []

    def execute(**options):
        if options["test"]:
            observations.append(state.applied("id", source=SOURCE)["result"])
        else:
            marker, = tmp_path.rglob("*.marker")
            observations.append(marker.read_text())
        return report(options["test"])

    provider.side_effect = execute
    assert state.applied("id", source=SOURCE)["result"] is True
    assert observations == [False, "uncertain " + SHA]
    assert provider.call_count == 2


@pytest.mark.parametrize("phase", ["uncertain", "applied"])
def test_marker_publication_failure(provider, tmp_path, monkeypatch, phase):
    original = state._marker.os.replace

    def replace(src, dst):
        if src.read_text().startswith(phase):
            raise OSError("sentinel")
        original(src, dst)

    monkeypatch.setattr(state._marker.os, "replace", replace)
    result = state.applied("id", source=SOURCE)
    assert result["result"] is False and "sentinel" not in str(result)
    assert provider.call_count == (1 if phase == "uncertain" else 2)
    if phase == "applied":
        assert state.applied("id", source=SOURCE)["result"] is False
        assert provider.call_count == 2


@pytest.fixture
def history(provider, monkeypatch):
    monkeypatch.setattr(api, "__opts__", state.__opts__, raising=False)
    return api.history


def test_history_read_only_legacy(history, provider, tmp_path):
    assert history("id") == {"result": True, "marker": None, "transitions": []}
    assert not list(tmp_path.iterdir())
    path = state._marker.marker_path(tmp_path, "MSSQLSERVER", "master", "id")
    path.parent.mkdir()
    for status in ("applied", "uncertain"):
        path.write_text(f"{status} {SHA}")
        assert history("id", instance_name="mssqlserver") == {
            "result": True, "marker": {"status": status, "sha256": SHA}, "transitions": []
        }
        assert history("id", database="other")["marker"] is None
        assert list(path.parent.iterdir()) == [path]
    path.write_text("sentinel")
    for report in (history("id"), history(""), history("id", database=None)):
        assert report["result"] is False and "sentinel" not in str(report)
    provider.assert_not_called()


def test_history_transitions(history, provider):
    expected = []
    for i in range(10):
        digest = f"{i:064x}"
        provider.digest = digest
        assert state.applied("id", source=SOURCE, run_on_change=True)["changes"]
        expected.extend({"status": s, "sha256": digest} for s in ("uncertain", "applied"))
    provider.side_effect = [OK, RuntimeError("sentinel")]
    assert state.applied("id", source=SOURCE, run_on_change=True)["result"] is False
    expected.append({"status": "uncertain", "sha256": SHA})
    assert history("id") == {"result": True, "marker": expected[-1], "transitions": expected[-16:]}
    assert state.applied("id", source=SOURCE)["result"] is False
    assert provider.call_count == 22


def test_history_failure_never_controls_replay(history, provider, tmp_path, monkeypatch):
    original = state._marker.os.replace

    def replace(src, dst):
        if dst.suffix == ".history":
            raise OSError("sentinel")
        original(src, dst)

    monkeypatch.setattr(state._marker.os, "replace", replace)
    assert state.applied("id", source=SOURCE)["changes"]
    marker, = tmp_path.rglob("*.marker")
    assert {p.suffix for p in marker.parent.iterdir()} == {".lock", ".marker"}
    marker.with_suffix(".history").write_text("sentinel")
    assert history("id") == {
        "result": True, "marker": {"status": "applied", "sha256": SHA}, "transitions": None
    }
    assert not state.applied("id", source=SOURCE)["changes"]
    assert sum(c.kwargs["confirm"] for c in provider.call_args_list) == 1
