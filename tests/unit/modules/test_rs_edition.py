"""Offline report edition lookup against SqlServerDsc e7eef6a reference data."""

import pytest

from saltext.mssql.modules import win_mssql_rs_package_mod as api


@pytest.mark.parametrize(
    "name,code,edition,label",
    [
        ("SSRS", 2176971986, "Developer", "SQL Server Developer"),
        ("PBIRS", 2017617798, "Developer", "Power BI Report Server - Developer"),
        ("PBIRS", 1369084056, "Evaluation", "Power BI Report Server - Evaluation"),
    ],
)
def test_edition_name_matches_pinned_reference(name, code, edition, label):
    assert api.edition_name(name=name.lower(), edition_id=code) == {
        "result": True,
        "name": name,
        "edition_id": code,
        "edition": edition,
        "edition_name": label,
        "known": True,
    }


@pytest.mark.parametrize("code", [0, 99999, 4294967295])
def test_unknown_id_is_not_an_error(code):
    assert api.edition_name("PBIRS", code) == {
        "result": True,
        "name": "PBIRS",
        "edition_id": code,
        "edition": "Unknown",
        "edition_name": "Unknown",
        "known": False,
    }


@pytest.mark.parametrize(
    "name,code",
    [
        ("SSRS", 2017617798),
        ("SSRS", 1369084056),
        ("PBIRS", 2176971986),
        ("MSSQLSERVER", 2176971986),
        (r"secret\SSRS", 99999),
        (None, 99999),
        ([], 99999),
    ],
)
def test_unsupported_product_or_pair_fails_closed(name, code):
    result = api.edition_name(name, code)
    assert result["result"] is False and result["error"]
    assert "secret" not in str(result) and "edition" not in result


@pytest.mark.parametrize(
    "signed,unsigned",
    [(-2117995310, 2176971986), (-2147483648, 2147483648), (-1, 4294967295)],
)
def test_signed_id_preserves_all_32_bits(signed, unsigned):
    assert api.edition_name("SSRS", signed) == api.edition_name("SSRS", unsigned)


def test_signed_id_cannot_bypass_product_guard():
    assert api.edition_name("PBIRS", -2117995310)["result"] is False


@pytest.mark.parametrize(
    "code",
    [True, False, None, 2017617798.0, "2017617798", "secret", [], {}, -2147483649, 4294967296],
)
def test_invalid_id_is_never_coerced_or_echoed(code):
    result = api.edition_name("PBIRS", code)
    assert result["result"] is False and "edition_id" in result["error"]
    assert "secret" not in str(result) and "edition" not in result
