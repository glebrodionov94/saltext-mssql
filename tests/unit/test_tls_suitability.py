"""Exercise the Windows certificate preflight without a store, key file or SQL instance."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from saltext.mssql.utils import _windows_provider as provider

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell required")


@pytest.fixture(scope="module")
def preflight():
    # Only execute the checks before key file lookup. Substitute a hashtable for
    # the sealed CSP type so that no private keys need to be created or opened.
    body = provider._ENGINE.split("function Get-KeyAccess", 1)[1]
    checks, boundary, _ = body.partition("$filename =")
    assert boundary
    checks = checks.replace("[System.Security.Cryptography.RSACryptoServiceProvider]", "[hashtable]")
    checks = checks.replace(
        "[System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()",
        "@{HostName='SQL01'; DomainName='example.org'}",
    )
    script = (
        "function Get-KeyAccess" + checks + "return 'accepted'\n}\n"
        + r"""
$ErrorActionPreference = 'Stop'
function Stop-Request($reason) { throw $reason }
function Get-Item { return $cert }
function Test-Candidate([scriptblock]$modify) {
    $p = @{dns_names=@('listener.example.org')}
    $eku = @{Oid=@{Value='2.5.29.37'}; EnhancedKeyUsages=@(@{Value='1.3.6.1.5.5.7.3.1'})}
    $usage = @{Oid=@{Value='2.5.29.15'}; KeyUsages=160}
    $info = @{MachineKeyStore=$true; KeyNumber=1}
    $cert = @{
        HasPrivateKey=$true; NotBefore=(Get-Date).AddDays(-1); NotAfter=(Get-Date).AddDays(1)
        Extensions=@($eku,$usage); PrivateKey=@{CspKeyContainerInfo=$info}
        DnsNameList=@(@{Unicode='sql01.example.org'},@{Unicode='LISTENER.example.org'})
    }
    . $modify
    try { Get-KeyAccess ('a' * 40) 'unused' } catch { $_.Exception.Message }
}
@{
    valid = Test-Candidate {}
    short = Test-Candidate { $cert.DnsNameList[0].Unicode='sql01' }
    no_usage = Test-Candidate { $cert.Extensions=@($eku) }
    single_san = Test-Candidate { $cert.Extensions += @{Oid=@{Value='2.5.29.17'}} }
    no_san = Test-Candidate {
        $p.dns_names=@()
        $cert.DnsNameList=@()
        $cert | Add-Member ScriptMethod GetNameInfo { 'sql01.example.org' }
    }
    missing_eku = Test-Candidate { $cert.Extensions=@($usage) }
    duplicate_eku = Test-Candidate { $cert.Extensions += $eku }
    expired = Test-Candidate { $cert.NotAfter=(Get-Date).AddDays(-1) }
    wrong_host = Test-Candidate { $cert.DnsNameList[0].Unicode='sql01.other.org' }
    missing_alias = Test-Candidate { $cert.DnsNameList[1].Unicode='*.example.org' }
    ambiguous_host = Test-Candidate { $cert.DnsNameList[0].Unicode='sql'+[char]0+'01' }
    ambiguous_alias = Test-Candidate {
        $cert.DnsNameList[1].Unicode='listen'+[char]0+'er.example.org'
    }
    duplicate_san = Test-Candidate {
        $san = @{Oid=@{Value='2.5.29.17'}}
        $cert.Extensions += @($san,$san)
    }
    client_only = Test-Candidate { $eku.EnhancedKeyUsages[0].Value='1.3.6.1.5.5.7.3.2' }
    signature = Test-Candidate { $info.KeyNumber=2 }
    user_key = Test-Candidate { $info.MachineKeyStore=$false }
    bad_usage = Test-Candidate { $usage.KeyUsages=128 }
    conflicting_usage = Test-Candidate {
        $cert.Extensions += @{Oid=@{Value='2.5.29.15'}; KeyUsages=128}
    }
} | ConvertTo-Json -Compress
"""
    )
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "candidate,expected",
    [
        ("valid", "accepted"),
        ("short", "accepted"),
        ("no_usage", "accepted"),
        ("single_san", "accepted"),
        ("no_san", "accepted"),
        ("missing_eku", "eku"),
        ("duplicate_eku", "eku"),
        ("expired", "certificate"),
        ("wrong_host", "dns"),
        ("missing_alias", "dns"),
        ("ambiguous_host", "dns"),
        ("ambiguous_alias", "dns"),
        ("duplicate_san", "dns"),
        ("client_only", "eku"),
        ("signature", "keyspec"),
        ("user_key", "keyspec"),
        ("bad_usage", "keyspec"),
        ("conflicting_usage", "keyspec"),
    ],
)
def test_certificate_preflight(preflight, candidate, expected):
    assert preflight[candidate] == expected
