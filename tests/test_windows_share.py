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
    assert "[ValidateSet('guest', 'password', 'remove', 'status')]" in TEXT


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


def test_undoes_only_what_spinema_changed() -> None:
    """Guest and the network deny right go back only if Spinema changed them (#236)."""
    for flag in ("GuestEnabledBySpinema", "GuestNetworkDenyRemovedBySpinema"):
        assert f"Set-State '{flag}' 1" in TEXT
        assert f"(Get-State '{flag}') -eq 1" in TEXT
        assert f"Clear-State '{flag}'" in TEXT


def test_password_mode_closes_guest_and_remove_closes_everything() -> None:
    password = TEXT[TEXT.index("    'password' {") : TEXT.index("    'remove' {")]
    remove = TEXT[TEXT.index("    'remove' {") : TEXT.index("    'status' {")]
    assert "Close-Guest" in password and "Publish-Share $UserName" in password
    for step in ("Unpublish-Share", "Close-User", "Close-Guest"):
        assert step in remove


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
