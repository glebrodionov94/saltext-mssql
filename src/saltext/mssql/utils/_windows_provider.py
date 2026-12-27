"""Fixed local Windows PowerShell operations. Request data travels only over stdin."""

import json
import os
import re
import subprocess

from saltext.mssql.utils._platform import require_windows

_COMMON = r"""
$ErrorActionPreference = 'Stop'
$WarningPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$p = [Console]::In.ReadToEnd() | ConvertFrom-Json
function Stop-Request([string]$reason) {
    $failure = @{error=$reason}
    if ($script:keyGranted) { $failure.key_granted = $true }
    $failure | ConvertTo-Json -Compress
    exit 0
}
function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
function Check-Revision($snapshot) {
    $revision = if ($null -eq $snapshot) { 'absent' } else {
        ConvertTo-Json -InputObject $snapshot -Depth 6 -Compress
    }
    $report = @{state=$snapshot; admin=(Test-Admin)}
    if ($null -ne $guard) {
        $report.guard = ConvertTo-Json -InputObject $guard -Depth 4 -Compress
        $revision = ConvertTo-Json -InputObject @($revision,$report.guard,$aclRevision) -Compress
    }
    if ($p.write) {
        if (!$report.admin) { Stop-Request 'admin' }
        if (![string]::Equals($revision,$p.revision,[StringComparison]::Ordinal)) { Stop-Request 'changed' }
    } else {
        $report.revision = $revision
        $report | ConvertTo-Json -Depth 8 -Compress
        exit 0
    }
}
"""

_ENGINE = r"""
$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')
$base = 'SOFTWARE\Microsoft\Microsoft SQL Server\'
$instances = $hive.OpenSubKey($base + 'Instance Names\SQL')
if (!$instances -or $instances.GetValue($p.instance) -ne $p.id) { Stop-Request 'instance' }
$path = $base + $p.id
$setup = $hive.OpenSubKey($path + '\Setup')
if (!$setup -or [string]::IsNullOrWhiteSpace($setup.GetValue('Edition')) -or
    ([version]($setup.GetValue('Version'))).Major -lt 11 -or
    $hive.OpenSubKey($path + '\Cluster')) { Stop-Request 'instance' }
$major = ([version]($setup.GetValue('Version'))).Major
$net = $hive.OpenSubKey($path + '\MSSQLServer\SuperSocketNetLib', [bool]$p.writeTls)
if (!$net) { Stop-Request 'instance' }
function Read-Binding {
    $bound = [string]$net.GetValue('Certificate','')
    $force = $net.GetValue('ForceEncryption',0)
    $strict = $net.GetValue('ForceStrictEncryption',0)
    if ($force -notin @(0,1) -or $strict -notin @(0,1)) { Stop-Request 'registry' }
    foreach ($setting in @('Certificate','ForceEncryption','ForceStrictEncryption')) {
        if ($setting -in $net.GetValueNames()) {
            $expectedType = if ($setting -eq 'Certificate') { 'String' } else { 'DWord' }
            if ($net.GetValueKind($setting).ToString() -ne $expectedType) { Stop-Request 'registry' }
        }
    }
    if ($bound -notmatch '\A(?:[a-fA-F0-9]{40})?\z') { Stop-Request 'registry' }
    return @{bound=$bound;force=$force;strict=$strict}
}
$binding = Read-Binding
$bound = $binding.bound
$force = $binding.force
$strict = $binding.strict
function Get-ServiceSnapshot {
    $services = @(Get-CimInstance -ClassName Win32_Service | Where-Object {
        [string]::Equals($_.Name,$p.service,[StringComparison]::OrdinalIgnoreCase)
    })
    if ($services.Count -ne 1) { Stop-Request 'service' }
    $svc = $services[0]
    $identity = $svc.StartName
    if ([string]::IsNullOrWhiteSpace($identity) -or [string]::IsNullOrWhiteSpace($svc.PathName) -or
        $svc.State -notin @('Running','Stopped') -or $null -eq $svc.ProcessId -or
        ($svc.State -eq 'Running') -ne ($svc.ProcessId -gt 0)) { Stop-Request 'service' }
    $guard = [ordered]@{
        name=$svc.Name; path=$svc.PathName; mode=$svc.StartMode; status=$svc.State; pid=$svc.ProcessId
        edition=$setup.GetValue('Edition'); version=$setup.GetValue('Version'); patch=$setup.GetValue('PatchLevel')
        strict=$strict
    }
    $processes = @()
    if ($svc.State -eq 'Running') {
        $processes = @(Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId=' + $svc.ProcessId))
        if ($processes.Count -ne 1 -or $processes[0].ProcessId -ne $svc.ProcessId -or
            !$processes[0].CreationDate) { Stop-Request 'service' }
        $guard.started = $processes[0].CreationDate.ToUniversalTime().Ticks.ToString()
    }
    return @{guard=$guard; identity=$identity; processes=$processes; svc=$svc}
}
$initial = Get-ServiceSnapshot
$svc = $initial.svc
$identity = $initial.identity
$processes = $initial.processes
$guard = $initial.guard
$baseline = ConvertTo-Json -InputObject $guard -Compress

function Check-Service {
    $current = Get-ServiceSnapshot
    $now = ConvertTo-Json -InputObject $current.guard -Compress
    if (![string]::Equals($baseline,$now,[StringComparison]::Ordinal) -or
        ![string]::Equals($identity,$current.identity,[StringComparison]::Ordinal) -or
        $instances.GetValue($p.instance) -ne $p.id -or $hive.OpenSubKey($path + '\Cluster')) {
        Stop-Request 'changed'
    }
}

function Check-Binding($certificate,$encryption) {
    Check-Service
    $current = Read-Binding
    if ($current.strict -ne $strict -or $current.force -ne $encryption -or
        ![string]::Equals($current.bound,$certificate,[StringComparison]::OrdinalIgnoreCase)) {
        Stop-Request 'changed'
    }
}

function Test-AccountPending {
    if ($svc.State -ne 'Running') { return $null }
    try {
        $ownerResult = Invoke-CimMethod -InputObject $processes[0] -MethodName GetOwnerSid
        if ($null -eq $ownerResult.ReturnValue -or $ownerResult.ReturnValue -ne 0 -or
            $ownerResult.Sid -notmatch '\AS-1-\d+(-\d+)+\z') { return $null }
        $account = $identity
        if ($account.StartsWith('.\')) { $account = $env:COMPUTERNAME + $account.Substring(1) }
        $configured = if ($account -eq 'LocalSystem') { 'S-1-5-18' } else {
            ([Security.Principal.NTAccount]$account).Translate([Security.Principal.SecurityIdentifier]).Value
        }
        return $configured -ne $ownerResult.Sid
    } catch { return $null }
}

function Get-KeyAccess([string]$hash, [string]$account) {
    if ($hash -notmatch '^[a-fA-F0-9]{40}$') { Stop-Request 'certificate' }
    $cert = Get-Item -LiteralPath ('Cert:\LocalMachine\My\' + $hash) -ErrorAction SilentlyContinue
    $now = Get-Date
    if (!$cert -or !$cert.HasPrivateKey -or $now -lt $cert.NotBefore -or
        $now -ge $cert.NotAfter) { Stop-Request 'certificate' }
    $eku = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' })
    if ($eku.Count -ne 1 -or
        '1.3.6.1.5.5.7.3.1' -notin @($eku[0].EnhancedKeyUsages | ForEach-Object { $_.Value })) {
        Stop-Request 'eku'
    }
    $usage = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.15' })
    if ($usage.Count -gt 1 -or
        ($usage.Count -eq 1 -and ([int]$usage[0].KeyUsages -band 160) -ne 160)) {
        Stop-Request 'keyspec'
    }
    $san = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.17' })
    if ($san.Count -gt 1) { Stop-Request 'dns' }
    # PowerShell's linguistic -in comparison can ignore embedded NULs.
    $names = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($entry in $cert.DnsNameList) { [void]$names.Add($entry.Unicode) }
    if (!$names.Count) { [void]$names.Add($cert.GetNameInfo('DnsName',$false)) }
    $local = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    $fqdn = ($local.HostName + '.' + $local.DomainName).TrimEnd('.')
    if (!$names.Contains($local.HostName) -and !$names.Contains($fqdn)) { Stop-Request 'dns' }
    foreach ($dns in $p.dns_names) {
        if (!$names.Contains($dns)) { Stop-Request 'dns' }
    }
    $key = $cert.PrivateKey
    if ($key -isnot [System.Security.Cryptography.RSACryptoServiceProvider] -or
        !$key.CspKeyContainerInfo.MachineKeyStore -or
        [int]$key.CspKeyContainerInfo.KeyNumber -ne 1) { Stop-Request 'keyspec' }
    $filename = $key.CspKeyContainerInfo.UniqueKeyContainerName
    if (!$filename -or $filename -in @('.','..') -or $filename -ne [IO.Path]::GetFileName($filename)) { Stop-Request 'keyspec' }
    $file = Join-Path $env:ProgramData ('Microsoft\Crypto\RSA\MachineKeys\' + $filename)
    if ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Stop-Request 'keyspec'
    }
    $acl = Get-Acl -LiteralPath $file
    if ($account -eq 'LocalSystem') { $account = 'NT AUTHORITY\SYSTEM' }
    if ($account.StartsWith('.\')) { $account = $env:COMPUTERNAME + $account.Substring(1) }
    $sid = ([System.Security.Principal.NTAccount]$account).Translate(
        [System.Security.Principal.SecurityIdentifier])
    $ids = @($sid.Value)
    $serviceKey = $hive.OpenSubKey('SYSTEM\CurrentControlSet\Services\' + $p.service)
    if ($serviceKey -and $serviceKey.GetValue('ServiceSidType',0) -eq 1) {
        $serviceSid = ([System.Security.Principal.NTAccount]('NT SERVICE\' + $p.service)).Translate(
            [System.Security.Principal.SecurityIdentifier])
        $ids += $serviceSid.Value
    }
    $rights = [int][Security.AccessControl.FileSystemRights]::Read
    $allowed = $false
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.IdentityReference.Value -notin $ids) { continue }
        $access = [int]$rule.FileSystemRights -band $rights
        if ($rule.AccessControlType -eq 'Deny' -and $access) { Stop-Request 'denied' }
        if ($rule.AccessControlType -eq 'Allow' -and $access -eq $rights) { $allowed = $true }
    }
    return @{allowed=$allowed; path=$file; acl=$acl; sid=$sid}
}
"""

_TLS = r"""
$access = $null
if ($p.thumbprint) {
    $access = Get-KeyAccess $p.thumbprint $identity
    $guard.key = $access.path
    $guard.sid = $access.sid.Value
    $aclRevision = $access.acl.Sddl
}
$state = [ordered]@{
    thumbprint=$bound.ToLowerInvariant(); force_encryption=[bool]$force
    strict=[bool]$strict; account=$identity; key_read=$access.allowed; service_state=$svc.State
}
Check-Binding $bound $force
Check-Revision $state
if ($strict) { Stop-Request 'strict' }
if ($access -and !$access.allowed) {
    if (!$p.grant_key_read) { Stop-Request 'denied' }
    $entry = [Security.AccessControl.FileSystemAccessRule]::new($access.sid,'Read','Allow')
    $access.acl.AddAccessRule($entry)
    Set-Acl -LiteralPath $access.path -AclObject $access.acl
    $verified = Get-KeyAccess $p.thumbprint $identity
    if (!$verified.allowed -or $verified.path -cne $access.path -or
        $verified.sid.Value -ne $access.sid.Value) { Stop-Request 'denied' }
    $script:keyGranted = $true
    Check-Binding $bound $force
}
$hadCert = 'Certificate' -in $net.GetValueNames()
$wroteCert = $false
try {
    if ($bound -ne $p.thumbprint) {
        $net.SetValue('Certificate',[string]$p.thumbprint,'String')
        $wroteCert = $true
        Check-Binding $p.thumbprint $force
    }
    if ([bool]$force -ne $p.force_encryption) {
        $net.SetValue('ForceEncryption',[int]$p.force_encryption,'DWord')
    }
    Check-Binding $p.thumbprint ([int]$p.force_encryption)
} catch {
    # The second setter can throw after committing. Never undo just the
    # certificate if encryption changed or the original target is uncertain.
    Check-Service
    $live = Read-Binding
    if ($wroteCert -and $live.force -eq $force -and $live.strict -eq $strict -and
        $live.bound -ceq $p.thumbprint) {
        if ($hadCert) { $net.SetValue('Certificate',$bound,'String') }
        else { $net.DeleteValue('Certificate') }
    }
    Stop-Request 'registry'
}
"""

_ACCOUNT = r"""
if ($p.gmsa -and ($major -lt 12 -or [Environment]::OSVersion.Version -lt [version]'6.3')) {
    Stop-Request 'gmsa'
}
$root = 'root\Microsoft\SqlServer'
$namespaces = @(Get-WmiObject -Namespace $root -Class __NAMESPACE |
    Where-Object { $_.Name -match '^ComputerManagement[0-9]+$' } |
    Sort-Object { [int]($_.Name -replace '^ComputerManagement','') } -Descending)
$item = $null
foreach ($ns in $namespaces) {
    try {
        $found = @(Get-WmiObject -Namespace ($root + '\' + $ns.Name) -Class SqlService |
            Where-Object { $_.ServiceName -eq $p.service })
    } catch { continue }
    if ($found.Count -gt 1) { Stop-Request 'provider' }
    if ($found.Count -eq 1) { $item = $found[0]; $guard.provider = $ns.Name; break }
}
if (!$item -or $item.ProcessId -ne $svc.ProcessId -or
    ![string]::Equals($item.StartName,$identity,[StringComparison]::OrdinalIgnoreCase) -or
    ![string]::Equals($item.ServiceName,$svc.Name,[StringComparison]::OrdinalIgnoreCase)) {
    Stop-Request 'provider'
}
$guard.force = $force
if ($p.account -and $p.engine -and $bound) {
    $access = Get-KeyAccess $bound $p.account
    if (!$access.allowed) { Stop-Request 'denied' }
    $guard.key = $access.path
    $guard.sid = $access.sid.Value
    $aclRevision = $access.acl.Sddl
}
$state = [ordered]@{
    account=$identity; service=$svc.Name; certificate=$bound
    service_state=$svc.State; restart_pending=(Test-AccountPending)
}
Check-Binding $bound $force
Check-Revision $state
$result = $item.SetServiceAccount([string]$p.account,[string]$p.password)
if (($result.ReturnValue -isnot [uint32] -and $result.ReturnValue -isnot [int]) -or
    $result.ReturnValue -ne 0) { Stop-Request 'account' }
"""

_FIREWALL = r"""
Import-Module NetSecurity
$marker = 'Managed by saltext-mssql'
$store = 'PersistentStore'
$items = @(Get-NetFirewallRule -PolicyStore $store |
    Where-Object { $_.Name -eq $p.rule })
if ($items.Count -gt 1 -or ($items.Count -and $items[0].Description -cne $marker)) {
    Stop-Request 'foreign'
}
if ($p.present) {
    $svc = @(Get-Service | Where-Object { $_.Name -eq $p.service })
    if ($svc.Count -ne 1) { Stop-Request 'service' }
}
$state = $null
if ($items.Count) {
    $rule = $items[0]
    $port = $rule | Get-NetFirewallPortFilter
    $addr = $rule | Get-NetFirewallAddressFilter
    $service = $rule | Get-NetFirewallServiceFilter
    $app = $rule | Get-NetFirewallApplicationFilter
    if (!$port -or !$addr -or !$service -or !$app) { Stop-Request 'foreign' }
    if ($rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or
        $rule.EdgeTraversalPolicy -ne 'Block' -or $app.Program -ne 'Any' -or
        [string]$addr.LocalAddress -ne 'Any' -or [string]$port.RemotePort -ne 'Any') {
        Stop-Request 'foreign'
    }
    $state = [ordered]@{
        service=[string]$service.Service; protocol=[string]$port.Protocol
        port=[string]$port.LocalPort; enabled=([string]$rule.Enabled -eq 'True')
        profiles=@(([string]$rule.Profile) -split ',\s*' | Sort-Object)
        remote_addresses=@($addr.RemoteAddress | Sort-Object)
    }
}
Check-Revision $state
if (!$p.present) {
    if (!$state) { Stop-Request 'changed' }
    Remove-NetFirewallRule -PolicyStore $store -Name $p.rule -Confirm:$false
} else {
    $params = @{
        PolicyStore=$store; Name=$p.rule; Description=$marker; Direction='Inbound'
        Action='Allow'; Enabled='True'; EdgeTraversalPolicy='Block'
        Profile=($p.profiles -join ','); RemoteAddress=[string[]]$p.remote_addresses
        Service=$p.service; Protocol=$p.protocol; LocalPort=[string]$p.port
    }
    if ($state) { Set-NetFirewallRule @params -Confirm:$false }
    else { New-NetFirewallRule @params -DisplayName $p.rule | Out-Null }
}
"""

_SCRIPTS = {
    "tls": _ENGINE + _TLS,
    "account": _ENGINE + _ACCOUNT,
    "firewall": _FIREWALL,
}
_ERRORS = {
    "admin": "Local administrator rights required",
    "changed": "Windows configuration changed during planning. Retry after inspecting it",
    "instance": "Requires a local standalone SQL Server 2012 or later instance",
    "service": "Check the selected Windows service, its stable state and process identity",
    "certificate": "Check LocalMachine/My, the certificate validity period and its private key",
    "eku": "Certificate requires the Server Authentication EKU",
    "dns": "Certificate must cover the local host and all requested DNS names",
    "keyspec": "Requires an RSA machine CSP key with AT_KEYEXCHANGE and compatible key usage",
    "denied": "Check private key Read access for the target SQL service identity",
    "registry": "Check SuperSocketNetLib and the key ACL before restarting SQL Server",
    "strict": "Strict encryption must be managed separately",
    "gmsa": "A gMSA requires SQL Server 2014 or later and Windows Server 2012 R2 or later",
    "provider": "Local SQL Server SqlService WMI provider unavailable",
    "account": "SQL WMI rejected the service account change. Check the service identity",
    "foreign": "Refusing to overwrite an unrelated or incompatible Windows Firewall rule",
}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate Windows provider field")
    return fields


def _plain(value):
    return isinstance(value, str) and bool(value) and not re.search(r"[;=\r\n]", value)


def _valid_snapshot(kind, data):
    fields = {"revision", "admin", "state"}
    evidence = set()
    if kind in ("tls", "account") and "guard" in data:
        if not isinstance(data["guard"], str) or not data["guard"].strip():
            return False
        fields.add("guard")
        evidence.add("service_state")
    if (set(data) != fields or type(data["admin"]) is not bool
            or not isinstance(data["revision"], str) or not data["revision"]):
        return False
    state = data["state"]
    if kind == "firewall" and state is None:
        return True
    if not isinstance(state, dict):
        return False
    if kind == "firewall":
        fields = {"service", "protocol", "port", "enabled", "profiles", "remote_addresses"}
        return (
            set(state) == fields and type(state["enabled"]) is bool
            and all(_plain(state[k]) for k in ("service", "protocol", "port"))
            and all(isinstance(state[k], list) and all(_plain(v) for v in state[k])
                    for k in ("profiles", "remote_addresses"))
        )
    if evidence and state.get("service_state") not in ("Running", "Stopped"):
        return False
    if not _plain(state.get("account")) or not state["account"].strip():
        return False
    if kind == "account":
        if evidence:
            evidence.add("restart_pending")
            pending = state.get("restart_pending")
            if pending is not None and (type(pending) is not bool or state["service_state"] != "Running"):
                return False
        return (
            set(state) == {"account", "service", "certificate"} | evidence
            and _plain(state["service"]) and isinstance(state["certificate"], str)
            and re.fullmatch(r"(?:[a-fA-F0-9]{40})?", state["certificate"]) is not None
        )
    return (
        set(state) == {"account", "strict", "thumbprint", "force_encryption", "key_read"} | evidence
        and type(state["strict"]) is bool and type(state["force_encryption"]) is bool
        and (state["key_read"] is None or type(state["key_read"]) is bool)
        and isinstance(state["thumbprint"], str)
        and re.fullmatch(r"(?:[a-fA-F0-9]{40})?", state["thumbprint"]) is not None
    )


class ProviderError(RuntimeError):
    """A controlled diagnostic with no native exception text."""

    key_granted = False


def run(kind, request, *, revision=None, password=None):
    """The password never enters command arguments, process environment or error text."""
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    writing = revision is not None
    data = dict(request, write=writing, writeTls=writing and kind == "tls", revision=revision)
    if writing and kind == "account":
        data["password"] = password
    script = _COMMON + _SCRIPTS[kind] + "\n@{written=$true} | ConvertTo-Json -Compress\n"
    try:
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps(data, ensure_ascii=True).encode("ascii"),
            capture_output=True, check=False, timeout=90,
        )
        if result.returncode:
            raise RuntimeError
        response = json.loads(result.stdout.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    except Exception:
        response = None
    if not isinstance(response, dict):
        raise ProviderError(f"Local {kind} provider failed. Inspect Windows configuration")
    if "error" in response:
        code = response["error"]
        reason = _ERRORS.get(code) if isinstance(code, str) else None
        failure = ProviderError(reason or "Windows provider rejected the request")
        if (kind == "tls" and writing and request.get("grant_key_read") is True
                and reason and response.get("key_granted") is True):
            failure.key_granted = True
        raise failure
    if writing:
        if set(response) != {"written"} or response["written"] is not True:
            raise ProviderError("The provider did not confirm the change")
    elif not _valid_snapshot(kind, response):
        raise ProviderError("Invalid snapshot from the Windows provider")
    return response
