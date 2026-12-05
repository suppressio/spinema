# How other machines open the Spinema share (#234, #236). Run elevated.
#
#   spinema-share.ps1 guest      no password: the Guest account is enabled (machine-wide)
#   spinema-share.ps1 password   local user "spinema" with a password asked here
#                                (or one line on standard input, for the installer)
#   spinema-share.ps1 remove     the share, the user and Spinema's machine changes go away
#   spinema-share.ps1 status     prints the current mode
#
# Spinema itself runs as the normal user and never touches the share. The installer
# calls this script; the Start menu shortcut "Spinema - share" runs it again later.
#
# Guest access needs the Guest account enabled (#230: an anonymous null session never
# reaches a share). Spinema records what it changed on the machine (Guest enabled,
# Guest removed from "Deny access to this computer from the network") under
# HKLM\SOFTWARE\Spinema, and undoes only that when switching to password or on remove.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('guest', 'password', 'remove', 'status')]
    [string]$Mode,
    # The shared folder; default <install dir>\share, this script being in <install dir>\tools.
    [string]$ShareDir
)
$ErrorActionPreference = 'Stop'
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

function Open-Guest {
    $guest = Get-GuestAccount
    if (-not $guest.Enabled) {
        Enable-LocalUser -SID $guest.SID
        Set-State 'GuestEnabledBySpinema' 1
    }
    $deny = @(Get-DenyNetworkLogon)
    $kept = @($deny | Where-Object { -not (Test-IsGuestEntry $_ $guest) })
    if ($kept.Count -ne $deny.Count) {
        Set-DenyNetworkLogon $kept
        Set-State 'GuestNetworkDenyRemovedBySpinema' 1
    }
}

function Close-Guest {
    $guest = Get-GuestAccount
    if ((Get-State 'GuestNetworkDenyRemovedBySpinema') -eq 1) {
        $deny = @(Get-DenyNetworkLogon)
        if (-not ($deny | Where-Object { Test-IsGuestEntry $_ $guest })) {
            Set-DenyNetworkLogon ($deny + "*$($guest.SID.Value)")
        }
        Clear-State 'GuestNetworkDenyRemovedBySpinema'
    }
    if ((Get-State 'GuestEnabledBySpinema') -eq 1) {
        Disable-LocalUser -SID $guest.SID
        Clear-State 'GuestEnabledBySpinema'
    }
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
}

function Unpublish-Share {
    Remove-SmbShare -Name $ShareName -Force -ErrorAction SilentlyContinue
    if (Test-Path $ShareDir) { Revoke-Read }
}

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and $Mode -ne 'status') { throw 'Run this as administrator.' }

switch ($Mode) {
    'guest' {
        if (-not (Test-Path $ShareDir)) { throw "No folder $ShareDir." }
        Write-Host 'Guest access enables the Guest account: a guest can then read every share of this PC open to Everyone.'
        Open-Guest
        Publish-Share $Everyone
        Close-User
        Set-State 'ShareAccess' 'guest'
    }
    'password' {
        if (-not (Test-Path $ShareDir)) { throw "No folder $ShareDir." }
        $password = Read-NewPassword
        Open-User $password
        Publish-Share $UserName
        Close-Guest
        Set-State 'ShareAccess' 'password'
    }
    'remove' {
        Unpublish-Share
        Close-User
        Close-Guest
        Clear-State 'ShareAccess'
    }
    'status' {
        $current = Get-State 'ShareAccess'
        if (-not $current) { $current = 'none' }
        Write-Output $current
    }
}
