"""The Windows share tool (#236): what it must keep, checked without running it.

It changes machine settings (accounts, user rights, shares), so it runs for real only
on a test VM; here its text is checked, and on Windows its syntax.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/windows/spinema-share.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")
PARAMS = TEXT[TEXT.index("param(") : TEXT.index("$ErrorActionPreference")]


def test_modes() -> None:
    assert ("[ValidateSet('follow', 'guest', 'password', 'remove', 'restore', 'status', "
            "'probe', 'changes')]") in TEXT


def _block(mode: str) -> str:
    start = TEXT.index(f"    '{mode}' {{")
    return TEXT[start : TEXT.index("\n    }", start)]


def test_ascii_only() -> None:
    """Windows PowerShell 5.1 reads a file without BOM in the ANSI code page."""
    assert TEXT.isascii()


def test_checked_out_with_crlf() -> None:
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert re.search(r"^\*\.ps1\s+text eol=crlf$", attributes, re.MULTILINE)


def test_errors_give_exit_code_1() -> None:
    """The installer reads the exit code; powershell -File gives 0 on an uncaught error."""
    assert "trap { Write-Error $_ -ErrorAction Continue; exit 1 }" in TEXT


def test_no_psscriptroot_in_parameter_defaults() -> None:
    """Empty there on Windows PowerShell 5.1: seen on the VM."""
    assert "$PSScriptRoot" not in PARAMS


def test_nothing_writes_the_mode() -> None:
    """PowerShell names ignore case: `$mode = ...` writes $Mode and fails its ValidateSet
    (seen on the VM)."""
    body = TEXT[len(PARAMS) + TEXT.index("param(") :]
    assert not re.search(r"\$mode\s*=(?!=)", body, re.IGNORECASE)


def test_records_each_original_value_once() -> None:
    """The PC's settings as they were before Spinema's first change: restore puts them back."""
    restore = TEXT[TEXT.index("function Restore-Original") : TEXT.index("function Get-Changes")]
    for name in ("OriginalGuestEnabled", "OriginalGuestDenied", "OriginalFileSharing"):
        assert f"Save-Original '{name}'" in TEXT
        assert f"Get-State '{name}'" in restore
        assert f"Clear-State '{name}'" in restore
    save = TEXT[TEXT.index("function Save-Original") : TEXT.index("function Restore-Original")]
    assert "if ($null -eq (Get-State $Name))" in save


def test_follow_changes_no_setting_of_the_pc() -> None:
    keep = _block("follow")
    for step in ("Set-GuestAccess", "Enable-FileSharing", "Restore-Original"):
        assert step not in keep
    assert "Publish-Share $Everyone" in keep


def test_follow_needs_file_sharing_on() -> None:
    assert "if (-not (Test-FileSharing))" in _block("follow")


def test_guest_and_password_switch_the_whole_pc() -> None:
    guest, password = _block("guest"), _block("password")
    assert "Enable-FileSharing" in guest and "Set-GuestAccess $true" in guest
    assert "Enable-FileSharing" in password and "Set-GuestAccess $false" in password
    assert "Publish-Share $UserName" in password


def test_remove_leaves_the_pc_settings_and_restore_puts_them_back() -> None:
    remove = _block("remove")
    assert "Unpublish-Share" in remove and "Close-User" in remove
    for step in ("Set-GuestAccess", "Restore-Original"):
        assert step not in remove
    assert "Restore-Original" in _block("restore")


def test_file_sharing_on_private_networks_only() -> None:
    """EnableRuleGroup(2, ...) splits Windows' rules and turns on only the private profile
    (checked on the VM)."""
    assert "EnableRuleGroup(2, $FileSharingGroup, $true)" in TEXT
    assert "EnableRuleGroup(7" not in TEXT and "EnableRuleGroup(4" not in TEXT


def test_probe_prints_one_machine_readable_line() -> None:
    """The installer reads it: <pc: guest|password> <file sharing: on|off> <share mode|none>."""
    assert 'Write-Output "$pc $files $current"' in _block("probe")


def test_guest_mode_warns_that_it_is_machine_wide() -> None:
    assert "a guest can then read every share of this PC open to Everyone" in TEXT


def test_the_user_has_no_interactive_logon() -> None:
    """Not added to Users, hidden from the sign-in screen."""
    assert "Add-LocalGroupMember" not in TEXT
    assert "SpecialAccounts\\UserList" in TEXT


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell's parser")
def test_parses_in_windows_powershell() -> None:
    powershell = shutil.which("powershell")
    assert powershell
    command = (
        "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{SCRIPT}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.ToString() }}; exit $e.Count"
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_refuses_a_32_bit_powershell() -> None:
    """No LocalAccounts module there, and its HKLM\\SOFTWARE is WOW6432Node (checked on the VM)."""
    assert "-not [Environment]::Is64BitProcess" in TEXT


def test_deny_list_is_always_an_array() -> None:
    """An empty list returned bare reaches the caller as $null."""
    assert TEXT.count("@(Get-DenyNetworkLogon)") == TEXT.count("Get-DenyNetworkLogon") - 1


def test_secedit_files_in_a_new_random_folder() -> None:
    """secedit /configure applies whatever a database it finds holds: no guessable names."""
    assert "[IO.Path]::GetRandomFileName()" in TEXT
    assert "$PID" not in TEXT


def test_no_progress_records_in_the_output() -> None:
    """Windows PowerShell 5.1 writes progress as CLIXML on a redirected stderr, which the
    installer captures with the probe line."""
    assert "$ProgressPreference = 'SilentlyContinue'" in TEXT


def test_file_sharing_partly_on_is_not_recorded_as_off() -> None:
    """restore would turn off rules the user had turned on before Spinema."""
    start = TEXT.index("function Enable-FileSharing")
    enable = TEXT[start : TEXT.index("function Restore-Original")]
    assert "if (-not (Test-AnyFileSharingRule))" in enable


def test_firewall_profile_read_as_text() -> None:
    """A CIM enum: `$_.Profile -band 2` throws an invalid cast in PowerShell 5.1 (VM)."""
    assert "$_.Profile -band" not in TEXT


def _function(name: str) -> str:
    start = TEXT.index(f"function {name}")
    return TEXT[start : TEXT.index("\n}", start)]


def test_switch_closes_what_is_open_on_the_share() -> None:
    """Recreating the share does not close handles already open: a guest streaming a
    movie kept reading after the switch to password (seen on the VM, #236)."""
    close = _function("Close-OpenFiles")
    assert "Get-SmbOpenFile" in close and "Close-SmbOpenFile" in close
    assert "Close-SmbSession" in close      # the sessions that held them log in again
    publish = _function("Publish-Share")
    assert publish.index("New-SmbShare") < publish.index("Close-OpenFiles")
    assert "Close-OpenFiles" in _function("Unpublish-Share")
    # never the reason a mode fails: no Server service, an open without a path
    assert "Get-SmbOpenFile -ErrorAction SilentlyContinue" in close
    assert "[string]$_.Path" in close


def test_status_hint_names_the_full_path() -> None:
    """The shortcut's window opens in System32, where the bare script name does not run
    (seen on the VM, #236)."""
    hint = next(line for line in _block("status").splitlines() if "Change it:" in line)
    assert "$PSCommandPath" in hint
