"""Local report product resources and narrowly projected edition evidence."""

import json
import ntpath
import subprocess

from saltext.mssql.utils import _rs_ops_provider as local

_MEDIA = {
    "SSRS": ("SQLServerReportingServices.exe", "Microsoft SQL Server Reporting Services"),
    "PBIRS": ("PowerBIReportServer.exe", "Microsoft Power BI Report Server"),
}

# SqlServerDsc ConvertTo-SqlDscEditionName at e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21.
_EDITIONS = {
    2176971986: ("SSRS", "Developer", "SQL Server Developer"),
    2017617798: ("PBIRS", "Developer", "Power BI Report Server - Developer"),
    1369084056: ("PBIRS", "Evaluation", "Power BI Report Server - Evaluation"),
}
_CIM = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$ns = 'root\Microsoft\SqlServer\ReportServer\RS_' + $request.name + '\v' + $request.major
$rows = @(Get-CimInstance -Namespace $ns -ClassName MSReportServer_Instance `
    -Property InstanceID,EditionID,IsSharePointIntegrated -OperationTimeoutSec 10 |
    Select-Object -First 2)
if ($rows.Count -ne 1 -or $rows[0].InstanceID -ne $request.name -or
    $rows[0].IsSharePointIntegrated -ne $false -or $null -eq $rows[0].EditionID) { exit 1 }
[Console]::Write([uint32]$rows[0].EditionID)
"""


def edition_labels(name, code):
    """Return short and display names; reject evidence for another product."""
    owner, edition, label = _EDITIONS.get(code, (name, "Unknown", "Unknown"))
    if owner != name:
        raise ValueError
    return edition, label


def edition(name, version):
    import win32api

    exe = ntpath.join(win32api.GetSystemDirectory(), r"WindowsPowerShell\v1.0\powershell.exe")
    request = {"name": name, "major": int(version.split(".")[0])}
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", _CIM],
        input=json.dumps(request).encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )
    code = json.loads(result.stdout)
    if type(code) is not int or not 0 <= code <= 0xFFFFFFFF:
        raise ValueError
    return {"edition_id": code, "edition": edition_labels(name, code)[0]}


def _version(info, key):
    high, low = info[key + "MS"], info[key + "LS"]
    if not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in (high, low)) or high < 65536:
        raise ValueError
    return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}"


def media(name, path):
    """Inspect fixed version resources, never execute media or initiate trust lookups."""
    import win32api

    leaf, product = _MEDIA[name]
    path = local.fixed_path(path, leaf)
    info = win32api.GetFileVersionInfo(path, "\\")
    translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
    if not 1 <= len(translations) <= 8:
        raise ValueError
    for lang, page in translations:
        field = rf"\StringFileInfo\{lang:04x}{page:04x}\ProductName"
        if win32api.GetFileVersionInfo(path, field) != product:
            raise ValueError
    return {
        "product": product,
        "product_version": _version(info, "ProductVersion"),
        "file_version": _version(info, "FileVersion"),
        "signature_checked": False,
    }


def _publisher(path, handle):
    """Return the primary embedded Authenticode signer under cache-only Windows policy."""
    import ctypes as ct
    from ctypes.wintypes import DWORD, HANDLE, LPCWSTR, LPWSTR
    from uuid import UUID

    class FileInfo(ct.Structure):
        _fields_ = [("size", DWORD), ("path", LPCWSTR), ("file", HANDLE), ("subject", ct.c_void_p)]

    class TrustData(ct.Structure):
        _fields_ = [
            ("size", DWORD), ("policy", ct.c_void_p), ("sip", ct.c_void_p),
            ("ui", DWORD), ("revocation", DWORD), ("choice", DWORD),
            ("info", ct.POINTER(FileInfo)), ("action", DWORD), ("state", HANDLE),
            ("url", LPWSTR), ("flags", DWORD), ("context", DWORD), ("settings", ct.c_void_p),
        ]

    class ProviderCert(ct.Structure):
        # Only the documented prefix of CRYPT_PROVIDER_CERT is read.
        _fields_ = [("size", DWORD), ("certificate", ct.c_void_p)]

    trust = ct.WinDLL("wintrust.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    verify = trust.WinVerifyTrust
    verify.argtypes = [HANDLE, ct.c_void_p, ct.POINTER(TrustData)]
    verify.restype = ct.c_long
    policy = UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee")  # GENERIC_VERIFY_V2
    guid = (ct.c_ubyte * 16).from_buffer_copy(policy.bytes_le)
    info = FileInfo(ct.sizeof(FileInfo), path, int(handle), None)
    # WTD_UI_NONE, WHOLECHAIN, CHOICE_FILE, STATEACTION_VERIFY. No network
    # retrieval, check revocation except the root, reject MD2/MD4.
    data = TrustData(size=ct.sizeof(TrustData), ui=2, revocation=1, choice=1,
                     info=ct.pointer(info), action=1, flags=0x1000 | 0x80 | 0x2000)
    try:
        if verify(-1, guid, ct.byref(data)) != 0 or not data.state:
            raise ValueError
        provider = trust.WTHelperProvDataFromStateData
        provider.argtypes = [HANDLE]
        provider.restype = ct.c_void_p
        signer = trust.WTHelperGetProvSignerFromChain
        signer.argtypes = [ct.c_void_p, DWORD, ct.c_int, DWORD]
        signer.restype = ct.c_void_p
        leaf = trust.WTHelperGetProvCertFromChain
        leaf.argtypes = [ct.c_void_p, DWORD]
        leaf.restype = ct.POINTER(ProviderCert)
        chain = provider(data.state)
        primary = chain and signer(chain, 0, False, 0)
        cert = primary and leaf(primary, 0)
        if not cert or not cert.contents.certificate:
            raise ValueError
        name = ct.WinDLL("crypt32.dll", winmode=0x800).CertGetNameStringW
        name.argtypes = [ct.c_void_p, DWORD, DWORD, ct.c_void_p, LPWSTR, DWORD]
        name.restype = DWORD
        # CERT_NAME_SIMPLE_DISPLAY_TYPE, subject (not issuer or countersigner).
        buf = ct.create_unicode_buffer(256)
        count = name(cert.contents.certificate, 4, 0, None, buf, len(buf))
        if not 1 < count < len(buf) or count != len(buf.value) + 1:
            raise ValueError
        return buf.value
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE even on trust failure
        verify(-1, guid, ct.byref(data))


def verified_media(name, path, digest):
    """Hold a read-only, deny-write/delete handle across all three checks."""
    import hashlib

    import win32file

    path = local.fixed_path(path, _MEDIA[name][0])
    handle = win32file.CreateFile(
        path, win32file.GENERIC_READ, win32file.FILE_SHARE_READ, None,
        win32file.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    try:
        if win32file.GetFileInformationByHandle(handle)[0] & 0x410:  # directory or reparse
            raise ValueError
        sha = hashlib.sha256()
        while True:
            status, block = win32file.ReadFile(handle, 1024 * 1024)
            if status:
                raise ValueError
            if not block:
                break
            sha.update(block)
        if sha.hexdigest() != digest.lower():
            raise ValueError
        win32file.SetFilePointer(handle, 0, win32file.FILE_BEGIN)
        publisher = _publisher(path, handle)
        if publisher != "Microsoft Corporation":
            raise ValueError
        return dict(media(name, path), signature_checked=True, sha256_matched=True,
                    publisher=publisher, cache_only=True)
    finally:
        handle.Close()
