"""Compile public SLS examples offline; never dispatch to a Salt master."""
from pathlib import Path

import jinja2
import pytest
import salt.config
import salt.state
import salt.utils.yaml

ROOT = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture
def lab():
    return salt.utils.yaml.safe_load((ROOT / "pillar.example").read_text())["sql_lab"]


def compile_example(name, lab, host="sql01", report=None, exists=False):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROOT)), undefined=jinja2.StrictUndefined)
    text = env.get_template(name + ".sls").render(
        pillar={"sql_lab": lab}, grains={"id": host},
        salt={"saltutil.runner": lambda *a, **kw: report,
              "win_mssql.database_info": lambda **kw: {"result": True, "exists": exists}},
    )
    compiler = salt.state.Compiler(salt.config.DEFAULT_MINION_OPTS.copy(), {})
    high = compiler.pad_funcs(salt.utils.yaml.safe_load(text))
    assert not compiler.verify_high(high)
    compiled = compiler.compile_high_data(high)
    chunks, errors = (compiled, []) if isinstance(compiled, list) else compiled
    assert not errors and chunks
    return chunks


def test_formula(lab):
    assert compile_example("sql_lab/init", lab)[0]["fun"] == "fail_without_changes"
    lab["allow_formula"] = True
    rows = compile_example("sql_lab/init", lab)
    assert {row["instance_name"] for row in rows} == {"MSSQLSERVER", "DEV"}
    assert all(row["state"] == "win_mssql_database" for row in rows)


LOCAL = {"primary": ("sql01", "allow_ag"), "secondary": ("sql02", "allow_ag"),
         "backup": ("sql01", "allow_backup"), "restore": ("sql-check", "allow_restore")}


@pytest.mark.parametrize("stage", LOCAL)
def test_local_stages(stage, lab):
    host, opt = LOCAL[stage]
    path = "sql_lab/" + stage
    assert compile_example(path, lab, host)[0]["fun"] == "fail_without_changes"
    lab[opt] = True
    assert compile_example(path, lab, "other")[0]["fun"] == "fail_without_changes"
    rows = compile_example(path, lab, host)
    # Salt 3007 returns chunks before requisite sorting. Check the actual edges.
    chunks = {row["__id__"]: row for row in rows}
    assert len(chunks) == len(rows) >= 2
    if stage in ("primary", "secondary"):
        assert chunks["lab_partner" if stage == "primary" else "lab_role"]["require"]
    if stage == "backup":
        assert chunks["lab_primary_role"]["role"] == "PRIMARY"
        assert {"win_mssql_ag": "lab_primary_role"} in chunks["lab_copy"]["require"]
        assert {"module": "lab_copy"} in chunks["lab_verify"]["require"]
    if stage == "restore":
        assert compile_example(path, lab, host, exists=True)[0]["fun"] == "fail_without_changes"
        assert {"module": "lab_verify"} in chunks["lab_restore"]["require"]
        params = chunks["lab_restore"]["win_mssql_backup.restore_database"]
        assert {"replace": False} in params and {"confirm": True} in params


@pytest.mark.parametrize("stage", ["ag", "backup", "restore", "compliance"])
def test_orchestration(stage, lab):
    path = "orch/" + stage
    hosts = ["sql-check"] if stage == "restore" else ["sql01", "sql02"]
    good = {"outcome": "success", "compliant": True, "instances": [{"name": "MSSQLSERVER"}]}
    report = dict.fromkeys(hosts, good)
    if stage != "compliance":
        assert compile_example(path, lab, report=report)[0]["fun"] == "fail_without_changes"
        lab["allow_" + stage] = True
    rows = compile_example(path, lab, report=report)
    if stage == "compliance":
        assert rows[0]["fun"] == "succeed_without_changes"
    else:
        assert all(row["tgt_type"] == "list" and row["expect_minions"] for row in rows)
        if stage == "ag":
            assert [row["tgt"] for row in rows] == [["sql01"], ["sql02"]]
            assert rows[1]["require"] == [{"salt": rows[0]["__id__"]}]
    for bad in ({}, {"outcome": "timed_out"}, {"outcome": "failed"}, dict(good, compliant=False),
                dict(good, instances=[])):
        report[hosts[-1]] = bad
        assert compile_example(path, lab, report=report)[0]["fun"] == "fail_without_changes"
    report.pop(hosts[-1])
    assert compile_example(path, lab, report=report)[0]["fun"] == "fail_without_changes"


def test_reactors_and_coverage(lab):
    expected = {"sql_lab/init", "orch/ag", "orch/backup", "orch/restore", "orch/compliance"}
    expected.update("sql_lab/" + stage for stage in LOCAL)
    for event in ("incident", "recovery"):
        path = "reactor/" + event
        expected.add(path)
        row, = compile_example(path, lab)
        assert (row["state"], row["fun"]) == ("runner", "event.send")
    assert {p.relative_to(ROOT).with_suffix("").as_posix() for p in ROOT.rglob("*.sls")} == expected


def test_native_render(tmp_path, lab):
    import salt.loader

    lab.update(allow_ag=True, allow_backup=True, allow_restore=True, allow_formula=True)
    opts = salt.config.DEFAULT_MINION_OPTS.copy()
    for key in ("cachedir", "pki_dir", "sock_dir", "conf_dir", "extension_modules", "log_file", "pidfile"):
        opts[key] = str(tmp_path / key)
    opts.update(root_dir=str(tmp_path), file_client="local", id="fixture28", minion_id_caching=False,
                file_roots={"base": [str(ROOT)]}, pillar_roots={"base": []},
                pillar={"sql_lab": lab}, grains={"id": "sql01"}, renderer="jinja|yaml",
                winrepo_remotes=[], winrepo_remotes_ng=[])

    def runner(name, kwarg):
        assert name == "win_mssql.compliance" and kwarg["expr_form"] == "list"
        return {host: {"outcome": "success", "compliant": True, "instances": [{"name": lab["instance"]}]}
                for host in kwarg["tgt"]}

    for path in ROOT.rglob("*.sls"):
        opts["grains"] = {"id": LOCAL.get(path.stem, ("sql01",))[0]}
        compiler = salt.state.Compiler(opts, salt.loader.render(opts, {"saltutil.runner": runner, "win_mssql.database_info": lambda **kw: {"result": True, "exists": False}}))
        high = compiler.render_template(str(path), saltenv="base")
        assert high and not compiler.verify_high(high), path
        compiled = compiler.compile_high_data(high)
        rows, errors = (compiled, []) if isinstance(compiled, list) else compiled
        assert not errors and rows and all(row["fun"] != "fail_without_changes" for row in rows), path
