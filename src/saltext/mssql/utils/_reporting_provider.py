"""Local native-mode reporting provider and signed standalone installer."""

import json
import os
import re
import subprocess

from saltext.mssql.utils._platform import require_windows

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$WarningPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$p = [Console]::In.ReadToEnd() | ConvertFrom-Json
function Finish($value) {
    ConvertTo-Json -InputObject $value -Depth 8 -Compress
    exit 0
}
function Fail([string]$reason) { Finish @{error=$reason} }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')
$base = 'SOFTWARE\Microsoft\Microsoft SQL Server\'
$key = $hive.OpenSubKey($base + 'Instance Names\RS')
$id = if ($key) { $key.GetValue($p.name) }
$service = if ($p.name -eq 'SSRS') { 'SQLServerReportingServices' } else { 'PowerBIReportServer' }
$svc = @(Get-Service | Where-Object { $_.Name -eq $service })
if ([bool]$id -ne [bool]$svc.Count) { Fail 'incomplete' }
$version = $null
if ($id) {
    $versionKey = $hive.OpenSubKey($base + $id + '\MSSQLServer\CurrentVersion')
    if (!$versionKey) { Fail 'incomplete' }
    $version = [string]$versionKey.GetValue('CurrentVersion')
    if (!$version) { Fail 'incomplete' }
}
if ($p.operation -eq 'inventory') {
    Finish @{installed=[bool]$id; version=$version; service=$service; admin=$admin}
}
if ($p.operation -in @('media','install')) {
    if (!$admin -or $id) { Fail 'changed' }
    function Assert-Staging($path) {
        $node = Get-Item -LiteralPath $path -Force
        if ($node -isnot [IO.FileInfo] -or $node.FullName -cne $path) { Fail 'media' }
        $trusted = @('S-1-5-18','S-1-5-32-544',
            'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
        $sid = [Security.Principal.SecurityIdentifier]
        while ($node) {
            if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { Fail 'media' }
            $acl = Get-Acl -LiteralPath $node.FullName
            if ($acl.GetOwner($sid).Value -notin $trusted) { Fail 'media' }
            $rules = $acl.GetAccessRules($true,$true,$sid)
            if (!$rules.Count) { Fail 'media' }
            foreach ($ace in $rules) {
                if ($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
                # Refuse write, delete, delete-child, ownership and DACL rights.
                $mask = if ($node.FullName -eq [IO.Path]::GetPathRoot($path)) { 0xD0140 } else { 0xD0156 }
                if ($ace.AccessControlType -eq 'Allow' -and $ace.IdentityReference.Value -notin $trusted -and
                    ($ace.FileSystemRights -band $mask)) { Fail 'media' }
            }
            $node = if ($node -is [IO.DirectoryInfo]) { $node.Parent } else { $node.Directory }
        }
    }
    Assert-Staging $p.path
    $file = Get-Item -LiteralPath $p.path
    $drive = [IO.DriveInfo]::new($file.PSDrive.Root)
    if ($drive.DriveType -ne 'Fixed' -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Fail 'media'
    }
    $stream = [IO.File]::Open($file.FullName,'Open','Read','Read')
    try {
        $hash = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash
        $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
        $product = $file.VersionInfo.ProductName + ' ' + $file.VersionInfo.FileDescription
        $expected = if ($p.name -eq 'SSRS') { 'SQL Server(?: [0-9]{4})? Reporting Services' } else { 'Power BI Report Server' }
        if ($hash -ne $p.digest -or $signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Microsoft Corporation' -or
            $product -notmatch $expected) { Fail 'media' }
        if ($p.operation -eq 'media') { Finish @{validated=$true} }
        $arguments = @('/quiet','/IAcceptLicenseTerms','/norestart',('/Edition=' + $p.edition))
        Assert-Staging $p.path
        if ((Get-FileHash -LiteralPath $p.path -Algorithm SHA256).Hash -ne $hash) { Fail 'media' }
        $proc = Start-Process -FilePath $file.FullName -WorkingDirectory $file.DirectoryName -Wait -PassThru -ArgumentList $arguments
        Finish @{exit_code=$proc.ExitCode}
    } finally { $stream.Dispose() }
}
if (!$id -or $svc[0].Status -ne 'Running') { Fail 'service' }
$root = 'root\Microsoft\SQLServer\ReportServer\RS_' + $p.name
$versions = @(Get-CimInstance -Namespace $root -ClassName __NAMESPACE |
    Where-Object { $_.Name -match '^v[0-9]+$' })
if ($versions.Count -ne 1 -or [int]$versions[0].Name.Substring(1) -lt 14) { Fail 'namespace' }
$ns = $root + '\' + $versions[0].Name + '\Admin'
$configs = @(Get-CimInstance -Namespace $ns -ClassName MSReportServer_ConfigurationSetting |
    Where-Object { $_.InstanceName -eq $p.name })
if ($configs.Count -ne 1 -or $configs[0].IsSharePointIntegrated) { Fail 'namespace' }
$c = $configs[0]
function Integer($value) {
    return ($value -is [int] -or $value -is [uint32] -or $value -is [uint16])
}
function Check-Columns($row, $fields) {
    if (!(Integer $row.Length) -or $row.Length -lt 0) { Fail 'method' }
    foreach ($field in $fields) {
        if (!$row.PSObject.Properties[$field]) { Fail 'method' }
        $column = $row.$field
        if ($null -eq $column -and $row.Length -eq 0) { continue }
        if ($column -isnot [array] -or $column.Count -ne $row.Length) { Fail 'method' }
    }
}
if ($c.IsSharePointIntegrated -isnot [bool] -or $c.IsInitialized -isnot [bool] -or
    $c.InstallationID -isnot [string] -or [guid]$c.InstallationID -eq [guid]::Empty -or
    $c.WindowsServiceIdentityActual -isnot [string] -or !$c.WindowsServiceIdentityActual.Trim() -or
    !(Integer $c.SecureConnectionLevel) -or $c.SecureConnectionLevel -notin @(0,1,2,3)) { Fail 'namespace' }
foreach ($field in @('DatabaseName','DatabaseServerName','DatabaseLogonType',
                     'VirtualDirectoryReportServer','VirtualDirectoryReportManager')) {
    if (!$c.PSObject.Properties[$field]) { Fail 'namespace' }
    if ($field -ne 'DatabaseLogonType' -and $null -ne $c.$field -and $c.$field -isnot [string]) { Fail 'namespace' }
}
$fresh = !$c.IsInitialized -and !$c.DatabaseName -and !$c.DatabaseServerName
if (!$fresh -and (!$c.DatabaseName -or !$c.DatabaseServerName)) { Fail 'namespace' }
if (!($fresh -and $null -eq $c.DatabaseLogonType) -and
    (!(Integer $c.DatabaseLogonType) -or $c.DatabaseLogonType -notin @(0,1,2))) { Fail 'namespace' }
function Invoke-ReportMethod([string]$method, [hashtable]$values) {
    $params = @{InputObject=$c; MethodName=$method}
    if ($values.Count) { $params.Arguments = $values }
    $r = Invoke-CimMethod @params
    if (@($r).Count -ne 1 -or !(Integer $r.HRESULT) -or $r.HRESULT -ne 0 -or
        ($null -ne $r.ReturnValue -and (!(Integer $r.ReturnValue) -or $r.ReturnValue -ne 0))) { Fail 'method' }
    return $r
}
$urls = Invoke-ReportMethod 'ListReservedUrls' @{}
Check-Columns $urls @('Application','UrlString')
$web = @()
$portal = @()
for ($i=0; $i -lt $urls.Application.Count; $i++) {
    if ($urls.Application[$i] -cnotin @('ReportServerWebService','ReportServerWebApp') -or
        $urls.UrlString[$i] -isnot [string] -or !$urls.UrlString[$i]) { Fail 'method' }
    if ($urls.Application[$i] -eq 'ReportServerWebService') { $web += $urls.UrlString[$i] }
    if ($urls.Application[$i] -eq 'ReportServerWebApp') { $portal += $urls.UrlString[$i] }
}
$lcid = [int](Get-CimInstance -ClassName Win32_OperatingSystem).OSLanguage
$webPorts = @()
$portalPorts = @()
if ($p.check_ssl) {
    $bindings = Invoke-ReportMethod 'ListSSLCertificateBindings' @{Lcid=$lcid}
    Check-Columns $bindings @('Application','IPAddress','CertificateHash','Port')
    if (@($bindings.Errors | Where-Object { $_ }).Count) { Fail 'binding' }
    for ($i=0; $i -lt $bindings.Application.Count; $i++) {
        if ($bindings.CertificateHash[$i] -notmatch '^[a-fA-F0-9]{40}$' -or
            !(Integer $bindings.Port[$i]) -or !$bindings.IPAddress[$i]) { Fail 'binding' }
        if ($bindings.Application[$i] -eq 'ReportServerWebService') { $webPorts += $bindings.Port[$i] }
        if ($bindings.Application[$i] -eq 'ReportServerWebApp') { $portalPorts += $bindings.Port[$i] }
    }
}
$state = [ordered]@{
    report_server_ports=@($webPorts | Sort-Object); reports_ports=@($portalPorts | Sort-Object)
    logon_type=$c.DatabaseLogonType; secure_connection_level=$c.SecureConnectionLevel
    installation_id=[string]$c.InstallationID; database=[string]$c.DatabaseName
    database_server=[string]$c.DatabaseServerName; initialized=[bool]$c.IsInitialized
    identity=[string]$c.WindowsServiceIdentityActual; version=$version
    report_server_directory=[string]$c.VirtualDirectoryReportServer
    reports_directory=[string]$c.VirtualDirectoryReportManager
    report_server_urls=@($web | Sort-Object); reports_urls=@($portal | Sort-Object)
    use_ssl=([int]$c.SecureConnectionLevel -gt 0)
}
$revision = ConvertTo-Json -InputObject @($state,$bindings.IPAddress,$bindings.CertificateHash) -Depth 5 -Compress
if ($p.operation -eq 'read') { Finish @{state=$state; revision=$revision; admin=$admin} }
if (!$admin -or $p.revision -cne $revision) { Fail 'changed' }
if ($p.operation -in @('scripts','bind')) {
    if ($state.database -or $state.initialized -or !$state.identity) { Fail 'catalog' }
    if ($p.operation -eq 'scripts') {
        $create = Invoke-ReportMethod 'GenerateDatabaseCreationScript' @{
            DatabaseName=$p.database; Lcid=$lcid; IsSharePointMode=$false
        }
        $rights = Invoke-ReportMethod 'GenerateDatabaseRightsScript' @{
            DatabaseName=$p.database; UserName=$state.identity; IsWindowsUser=$true; IsRemote=$false
        }
        Finish @{creation=$create.Script; rights=$rights.Script}
    }
    $null = Invoke-ReportMethod 'SetDatabaseConnection' @{
        Server=$p.server; DatabaseName=$p.database; CredentialsType=2; Username=''; Password=''
    }
    Finish @{written=$true}
}
if ($p.operation -eq 'change') {
    $app = if ($p.application -eq 'web') { 'ReportServerWebService' } else { 'ReportServerWebApp' }
    switch ($p.method) {
        'SetVirtualDirectory' {
            $null = Invoke-ReportMethod 'SetVirtualDirectory' @{
                Application=$app; VirtualDirectory=$p.value; Lcid=$lcid
            }
        }
        'ReserveURL' {
            $null = Invoke-ReportMethod 'ReserveURL' @{Application=$app; UrlString=$p.value; Lcid=$lcid}
        }
        'SetSecureConnectionLevel' {
            $null = Invoke-ReportMethod 'SetSecureConnectionLevel' @{Level=[int]$p.value}
        }
        default { Fail 'method' }
    }
    Finish @{written=$true}
}
Fail 'method'
"""

_ERRORS = {
    "incomplete": "Inconsistent reporting service registration. Inspect the installation",
    "changed": "Check administrator rights and concurrent reporting configuration changes",
    "media": "Check the local installer product, Microsoft signature and SHA-256",
    "service": "Install and start the local report service first",
    "namespace": "Expected a unique native-mode report server WMI provider v14 or later",
    "method": "Reporting Services rejected a WMI operation. Inspect the local report server log",
    "binding": "Check the report server HTTPS certificate bindings",
    "catalog": "Requires a fresh report instance with a service identity and no catalog",
}


def _valid_configuration(state):
    text = {"installation_id", "database", "database_server", "identity", "version",
            "report_server_directory", "reports_directory"}
    urls = {"report_server_urls", "reports_urls"}
    ports = {"report_server_ports", "reports_ports"}
    expected = text | urls | ports | {"logon_type", "initialized", "use_ssl", "secure_connection_level"}
    if not isinstance(state, dict) or set(state) != expected:
        return False
    return (
        type(state["initialized"]) is bool and type(state["use_ssl"]) is bool
        and type(state["secure_connection_level"]) is int and 0 <= state["secure_connection_level"] <= 3
        and state["use_ssl"] == (state["secure_connection_level"] > 0)
        and ((type(state["logon_type"]) is int and state["logon_type"] in (0, 1, 2))
             or (state["logon_type"] is None and not state["initialized"]
                 and not state["database"] and not state["database_server"]))
        and all(isinstance(state[k], str) and not re.search(r"[;=\x0d\n]", state[k]) for k in text)
        and all(isinstance(state[k], list) for k in urls | ports)
        and all(type(port) is int and 0 < port <= 65535 for k in ports for port in state[k])
        and all(isinstance(url, str) and re.fullmatch(r"https?://[^;=@?#\s]+", url, re.I)
                for k in urls for url in state[k])
    )


def _valid_response(operation, data):
    if operation == "inventory":
        return (
            set(data) == {"installed", "admin", "service", "version"}
            and type(data["installed"]) is bool and type(data["admin"]) is bool
            and data["service"] in ("SQLServerReportingServices", "PowerBIReportServer")
            and (data["version"] is None or isinstance(data["version"], str)
                 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", data["version"]) is not None)
        )
    if operation == "install":
        return type(data.get("exit_code")) is int
    if operation == "read":
        return (
            set(data) == {"admin", "revision", "state"} and type(data["admin"]) is bool
            and isinstance(data["revision"], str) and bool(data["revision"])
            and _valid_configuration(data["state"])
        )
    return True


class ProviderError(RuntimeError):
    """A controlled diagnostic with no native exception text."""


def run(name, operation, **options):
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    try:
        proc = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
            input=json.dumps(dict(options, name=name, operation=operation)).encode("ascii"),
            capture_output=True, timeout=3600 if operation == "install" else 120, check=False,
        )
        if proc.returncode:
            raise RuntimeError
        data = json.loads(proc.stdout.decode("utf-8-sig"))
    except Exception:
        data = None
    if not isinstance(data, dict):
        raise ProviderError(f"Local report server {operation} failed. Inspect the host before retrying")
    if "error" in data:
        code = data["error"]
        reason = _ERRORS.get(code) if isinstance(code, str) else None
        raise ProviderError(reason or "Reporting provider failed")
    if not _valid_response(operation, data):
        raise ProviderError("Invalid response from the reporting provider")
    return data
