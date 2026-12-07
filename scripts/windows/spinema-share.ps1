# How other machines open the Spinema share (#234, #236, #232). Run elevated.
#
#   spinema-share.ps1 follow     follow this PC's sharing as it is: the share is read by
#                                Everyone, so by a guest if the PC allows guests, else by
#                                any account of this PC; no setting of the PC changes
#   spinema-share.ps1 guest      the whole PC to guest access: the Guest account on (what
#                                Windows calls password protected sharing off)
#   spinema-share.ps1 password   the whole PC to password protected sharing (Guest off),
#                                and the share for the local user "spinema", with a
#                                password asked here (or one line on standard input)
#   spinema-share.ps1 remove     the share and the user "spinema" go; the PC's settings stay
#   spinema-share.ps1 restore    the PC's settings back as before Spinema changed them
#   spinema-share.ps1 status     what is set now, for a person
#   spinema-share.ps1 probe      the same for the installer: "<guest|password> <on|off> <mode|none>"
#   spinema-share.ps1 changes    what Spinema changed on the PC, one line (empty: nothing)
#
# guest and password also turn on Windows' file sharing for private networks. Spinema
# records the value each PC setting had before its first change (Guest enabled, Guest's
# "Deny access to this computer from the network" entry, file sharing) under
# HKLM\SOFTWARE\Spinema: restore puts them back; the uninstaller asks first.
#
# Spinema itself runs as the normal user and never touches the share. The installer
# calls this script; the Start menu shortcut "Spinema - share" runs it again later.
#
# Guest access needs the Guest account enabled (#230: an anonymous null session never
# reaches a share).
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('follow', 'guest', 'password', 'remove', 'restore', 'status', 'probe', 'changes')]
    [string]$Mode,
    # The shared folder; default <install dir>\share, this script being in <install dir>\tools.
    [string]$ShareDir
)
$ErrorActionPreference = 'Stop'
# No progress records: on a redirected stderr Windows PowerShell 5.1 writes them as
# CLIXML, which the installer would read together with the probe line.
$ProgressPreference = 'SilentlyContinue'
# Any error ends the script with exit code 1: the installer checks it.
trap { Write-Error $_ -ErrorAction Continue; exit 1 }
# Windows PowerShell 5.1 has no $PSScriptRoot in parameter defaults.
if (-not $ShareDir) { $ShareDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'share' }
# A 32-bit PowerShell (started by a 32-bit installer) has no LocalAccounts module and
# would keep its state under WOW6432Node, where the 64-bit shortcut never looks.
if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {
    throw 'Run this with the 64-bit PowerShell (%windir%\sysnative\WindowsPowerShell\v1.0\powershell.exe from a 32-bit process).'
}

$ShareName = 'Spinema'
$UserName = 'spinema'
$StateKey = 'HKLM:\SOFTWARE\Spinema'
$Everyone = 'S-1-1-0'
# Windows' "File and Printer Sharing" firewall rule group, by its resource name (the
# display name is localized)
$FileSharingGroup = '@FirewallAPI.dll,-28502'
$HiddenUsers = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'

function Get-State([string]$Name) {
    $item = Get-ItemProperty -Path $StateKey -Name $Name -ErrorAction SilentlyContinue
    if ($null -eq $item) { return $null }
    return $item.$Name
}

function Set-State([string]$Name, $Value) {
    if (-not (Test-Path $StateKey)) { New-Item -Path $StateKey -Force | Out-Null }
    Set-ItemProperty -Path $StateKey -Name $Name -Value $Value
}

function Clear-State([string]$Name) {
    Remove-ItemProperty -Path $StateKey -Name $Name -ErrorAction SilentlyContinue
}

function Get-GuestAccount {
    # The built-in Guest is RID 501; its name is localized.
    Get-LocalUser | Where-Object { $_.SID.Value -match '-501$' } | Select-Object -First 1
}

function Get-AccountName([string]$Sid) {
    (New-Object Security.Principal.SecurityIdentifier $Sid).Translate([Security.Principal.NTAccount]).Value
}

# "Deny access to this computer from the network" (SeDenyNetworkLogonRight), read and
# written with secedit: the only built-in tool for user rights. Its files go in a new
# folder with a random name: secedit /configure applies whatever a database it finds
# already holds, so a predictable name in a shared TEMP (SYSTEM's) could be planted.
function New-WorkFolder {
    $dir = Join-Path $env:TEMP ('spinema-' + [IO.Path]::GetRandomFileName())
    New-Item -ItemType Directory -Path $dir | Out-Null
    return $dir
}

# Always an array (callers wrap it in @()): an empty one would reach them as $null.
function Get-DenyNetworkLogon {
    $dir = New-WorkFolder
    try {
        $inf = Join-Path $dir 'rights.inf'
        secedit /export /areas USER_RIGHTS /cfg $inf | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "secedit /export failed ($LASTEXITCODE)" }
        $line = Get-Content $inf | Where-Object { $_ -match '^SeDenyNetworkLogonRight\s*=' }
        if (-not $line) { return }
        ($line -replace '^SeDenyNetworkLogonRight\s*=\s*', '').Split(',') |
            ForEach-Object { $_.Trim() } | Where-Object { $_ }
    } finally {
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
    }
}

function Set-DenyNetworkLogon([string[]]$Entries) {
    $dir = New-WorkFolder
    try {
        $inf = Join-Path $dir 'rights.inf'
        Set-Content -Path $inf -Encoding Unicode -Value @(
            '[Unicode]', 'Unicode=yes',
            '[Version]', 'signature="$CHICAGO$"', 'Revision=1',
            '[Privilege Rights]', "SeDenyNetworkLogonRight = $($Entries -join ',')")
        secedit /configure /db (Join-Path $dir 'rights.sdb') /cfg $inf /areas USER_RIGHTS /quiet | Out-Null
        # 3: done with warnings (e.g. an entry naming an account that no longer exists).
        if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 3) { throw "secedit /configure failed ($LASTEXITCODE)" }
    } finally {
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
    }
}

# Only the local Guest: by SID, by bare name, or as COMPUTER\name (never DOMAIN\Guest).
function Test-IsGuestEntry([string]$Entry, $Guest) {
    $Entry -eq "*$($Guest.SID.Value)" -or $Entry -eq $Guest.Name -or $Entry -eq "$env:COMPUTERNAME\$($Guest.Name)"
}

# The value a PC setting had before Spinema's first change to it: kept, never overwritten.
function Save-Original([string]$Name, [int]$Value) {
    if ($null -eq (Get-State $Name)) { Set-State $Name $Value }
}

function Test-GuestDenied($Guest) {
    [bool](@(Get-DenyNetworkLogon) | Where-Object { Test-IsGuestEntry $_ $Guest })
}

# "guest" when a guest can log on from the network (Windows: password protected sharing
# off), else "password".
function Get-PcMode {
    $guest = Get-GuestAccount
    if ($guest.Enabled -and -not (Test-GuestDenied $guest)) { return 'guest' }
    return 'password'
}

function Set-GuestAccess([bool]$On) {
    $guest = Get-GuestAccount
    if ($On) {
        if (-not $guest.Enabled) {
            Save-Original 'OriginalGuestEnabled' 0
            Enable-LocalUser -SID $guest.SID
        }
        $deny = @(Get-DenyNetworkLogon)
        $kept = @($deny | Where-Object { -not (Test-IsGuestEntry $_ $guest) })
        if ($kept.Count -ne $deny.Count) {
            Save-Original 'OriginalGuestDenied' 1
            Set-DenyNetworkLogon $kept
        }
    } elseif ($guest.Enabled) {
        Save-Original 'OriginalGuestEnabled' 1
        Disable-LocalUser -SID $guest.SID
    }
}

function Get-Firewall { New-Object -ComObject HNetCfg.FwPolicy2 }

# Windows' file sharing on the private profile (2), as Settings shows it.
function Test-FileSharing {
    (Get-Firewall).IsRuleGroupEnabled(2, $FileSharingGroup)
}

# Any rule of the group on for the private profile: the group partly on, as a user may
# have set it (only ping, say); recorded as off, restore would turn those rules off too.
# Profile is a CIM enum: -band on it fails in Windows PowerShell 5.1 (seen on the VM).
function Test-AnyFileSharingRule {
    [bool](Get-NetFirewallRule -Group $FileSharingGroup -ErrorAction SilentlyContinue |
        Where-Object { $_.Enabled -eq 'True' -and $_.Profile.ToString() -match 'Private|Any' })
}

function Enable-FileSharing {
    if (-not (Test-FileSharing)) {
        if (-not (Test-AnyFileSharingRule)) { Save-Original 'OriginalFileSharing' 0 }
        # private only: Windows splits rules shared with the public profile (checked on the VM)
        (Get-Firewall).EnableRuleGroup(2, $FileSharingGroup, $true)
    }
}

function Restore-Original {
    $guest = Get-GuestAccount
    $enabled = Get-State 'OriginalGuestEnabled'
    if ($null -ne $enabled) {
        if ($enabled -eq 1) { Enable-LocalUser -SID $guest.SID } else { Disable-LocalUser -SID $guest.SID }
        Clear-State 'OriginalGuestEnabled'
    }
    $denied = Get-State 'OriginalGuestDenied'
    if ($null -ne $denied) {
        $deny = @(Get-DenyNetworkLogon)
        if ($denied -eq 1 -and -not ($deny | Where-Object { Test-IsGuestEntry $_ $guest })) {
            Set-DenyNetworkLogon ($deny + "*$($guest.SID.Value)")
        }
        Clear-State 'OriginalGuestDenied'
    }
    $sharing = Get-State 'OriginalFileSharing'
    if ($null -ne $sharing) {
        (Get-Firewall).EnableRuleGroup(2, $FileSharingGroup, ($sharing -eq 1))
        Clear-State 'OriginalFileSharing'
    }
}

# What differs now from the recorded original values, in words.
function Get-Changes {
    $guest = Get-GuestAccount
    $changes = @()
    $sharing = Get-State 'OriginalFileSharing'
    if ($sharing -eq 0 -and (Test-FileSharing)) { $changes += 'file sharing turned on (private networks)' }
    $enabled = Get-State 'OriginalGuestEnabled'
    if ($enabled -eq 0 -and $guest.Enabled) { $changes += 'Guest account turned on (password protected sharing off)' }
    if ($enabled -eq 1 -and -not $guest.Enabled) { $changes += 'Guest account turned off (password protected sharing on)' }
    if ((Get-State 'OriginalGuestDenied') -eq 1 -and -not (Test-GuestDenied $guest)) {
        $changes += 'Guest allowed to log on from the network'
    }
    return $changes
}

function ConvertTo-PlainText([Security.SecureString]$Secure) {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Read-NewPassword {
    if ([Console]::IsInputRedirected) {
        $line = [Console]::In.ReadLine()
        if (-not $line) { throw 'No password on standard input.' }
        return (ConvertTo-SecureString $line -AsPlainText -Force)
    }
    while ($true) {
        $first = Read-Host -AsSecureString "Password for the user '$UserName' (the glasses log in with it)"
        $again = Read-Host -AsSecureString 'Again'
        $a = ConvertTo-PlainText $first
        $b = ConvertTo-PlainText $again
        if (-not $a) { Write-Host 'The password cannot be empty.'; continue }
        if ($a -ne $b) { Write-Host 'The two passwords differ, again.'; continue }
        return $first
    }
}

function Open-User([Security.SecureString]$Password) {
    $user = Get-LocalUser -Name $UserName -ErrorAction SilentlyContinue
    if ($null -eq $user) {
        # Not added to Users: no interactive logon, only the network one (Everyone).
        New-LocalUser -Name $UserName -Password $Password -PasswordNeverExpires `
            -UserMayNotChangePassword -AccountNeverExpires `
            -Description 'Reads the Spinema share from the network' | Out-Null
    } else {
        Set-LocalUser -Name $UserName -Password $Password
        Enable-LocalUser -Name $UserName
    }
    if (-not (Test-Path $HiddenUsers)) { New-Item -Path $HiddenUsers -Force | Out-Null }
    Set-ItemProperty -Path $HiddenUsers -Name $UserName -Type DWord -Value 0
}

function Close-User {
    if (Get-LocalUser -Name $UserName -ErrorAction SilentlyContinue) {
        Remove-LocalUser -Name $UserName
    }
    Remove-ItemProperty -Path $HiddenUsers -Name $UserName -ErrorAction SilentlyContinue
}

# The share and the NTFS read right of share\ for one account only. Users keep Modify,
# given by the installer: the user's Spinema mounts Disks there.
function Revoke-Read {
    icacls $ShareDir /remove:g "*$Everyone" | Out-Null
    # icacls fails on an account that does not exist (stderr is an error under Stop).
    if (Get-LocalUser -Name $UserName -ErrorAction SilentlyContinue) {
        icacls $ShareDir /remove:g $UserName | Out-Null
    }
}

# What a client has open on the share, and its session. A new share or new rights hold
# for new opens only: a guest streaming a movie went on reading after the switch to
# password (seen on the VM). Its client connects again, under the new rules.
function Close-OpenFiles {
    # No Server service, nothing open: nothing to close (remove must still succeed).
    # Path can be empty (named pipes); the share root itself has no trailing \.
    $dir = $ShareDir.TrimEnd('\')
    $open = @(Get-SmbOpenFile -ErrorAction SilentlyContinue | Where-Object {
        $path = [string]$_.Path
        $path -ieq $dir -or $path.StartsWith("$dir\", [StringComparison]::OrdinalIgnoreCase) })
    if (-not $open.Count) { return }
    $sessions = @($open | ForEach-Object { $_.SessionId } | Sort-Object -Unique)
    $open | Close-SmbOpenFile -Force -ErrorAction SilentlyContinue
    foreach ($id in $sessions) {
        Close-SmbSession -SessionId $id -Force -ErrorAction SilentlyContinue
    }
}

function Publish-Share([string]$Account) {
    # Cleared first: if a step below fails, status says none rather than the old mode.
    Clear-State 'ShareAccess'
    Remove-SmbShare -Name $ShareName -Force -ErrorAction SilentlyContinue
    Revoke-Read
    $grantee = if ($Account -eq $Everyone) { "*$Everyone" } else { $Account }
    icacls $ShareDir /grant "${grantee}:(OI)(CI)RX" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed on $ShareDir ($LASTEXITCODE)" }
    $name = if ($Account -eq $Everyone) { Get-AccountName $Everyone } else { "$env:COMPUTERNAME\$Account" }
    New-SmbShare -Name $ShareName -Path $ShareDir -ReadAccess $name `
        -Description 'Spinema: 3D discs as files' | Out-Null
    Close-OpenFiles
}

function Unpublish-Share {
    Remove-SmbShare -Name $ShareName -Force -ErrorAction SilentlyContinue
    if (Test-Path $ShareDir) { Revoke-Read; Close-OpenFiles }
}

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and $Mode -ne 'status') { throw 'Run this as administrator.' }

switch ($Mode) {
    'follow' {
        if (-not (Test-Path $ShareDir)) { throw "No folder $ShareDir." }
        if (-not (Test-FileSharing)) {
            throw 'File sharing is off on this PC (private networks): choose guest or password, which turn it on.'
        }
        if ((Get-PcMode) -eq 'guest') {
            Write-Host 'This PC allows guests: anyone on the network can read the Spinema share.'
        } else {
            Write-Host 'Other devices log in with an account of this PC to read the Spinema share.'
        }
        Publish-Share $Everyone
        Close-User
        Set-State 'ShareAccess' 'follow'
    }
    'guest' {
        if (-not (Test-Path $ShareDir)) { throw "No folder $ShareDir." }
        Write-Host 'Guest access enables the Guest account: a guest can then read every share of this PC open to Everyone.'
        Enable-FileSharing
        Set-GuestAccess $true
        Publish-Share $Everyone
        Close-User
        Set-State 'ShareAccess' 'guest'
    }
    'password' {
        if (-not (Test-Path $ShareDir)) { throw "No folder $ShareDir." }
        $password = Read-NewPassword
        Enable-FileSharing
        Open-User $password
        Publish-Share $UserName
        Set-GuestAccess $false
        Set-State 'ShareAccess' 'password'
    }
    'remove' {
        Unpublish-Share
        Close-User
        Clear-State 'ShareAccess'
    }
    'restore' {
        Restore-Original
    }
    'status' {
        $current = Get-State 'ShareAccess'
        if (-not $current) { $current = 'none' }
        Write-Output "Spinema share: $current"
        if ($admin) {
            $pps = if ((Get-PcMode) -eq 'guest') { 'off (guests allowed)' } else { 'on' }
            $files = if (Test-FileSharing) { 'on' } else { 'off' }
            Write-Output "This PC: password protected sharing $pps, file sharing $files (private networks)"
            $changes = @(Get-Changes)
            if ($changes.Count) { Write-Output "Changed by Spinema: $($changes -join '; ')" }
        }
        # the full path: the Start menu shortcut's window opens in System32
        Write-Output "Change it: & `"$PSCommandPath`" follow | guest | password | remove | restore"
    }
    'probe' {
        $current = Get-State 'ShareAccess'
        if (-not $current) { $current = 'none' }
        $pc = Get-PcMode
        $files = if (Test-FileSharing) { 'on' } else { 'off' }
        Write-Output "$pc $files $current"
    }
    'changes' {
        Write-Output ((@(Get-Changes)) -join '; ')
    }
}
