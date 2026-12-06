"""The Windows installer (#232): NSIS script and build wrapper, checked without
running them (makensis and a Windows machine are not available in the unit tests)."""
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
NSI = (ROOT / "scripts/windows/spinema-installer.nsi").read_text(encoding="utf-8")
BUILD = (ROOT / "scripts/build-windows-installer.sh").read_text(encoding="utf-8")
SHARE_SECTION = NSI[NSI.index('Section "Share"') : NSI.index('Section "Firewall"')]
UNINSTALL_SECTION = NSI[NSI.index('Section "Uninstall"') :]
FIREWALL_SECTION = NSI[
    NSI.index('Section "Firewall" SecFirewall') : NSI.index('Section "Uninstall"')
]
DEFINES = ("STAGE_DIR", "LAUNCHER", "SHARE_SCRIPT", "LICENSE_FILE", "WINFSP_MSI",
           "VERSION", "OUT_FILE")


def test_required_defines_are_checked() -> None:
    for name in DEFINES:
        assert name in NSI.split("!ifndef", 1)[1].split("!endif", 1)[0]


def test_runs_per_machine_as_admin() -> None:
    assert "RequestExecutionLevel admin" in NSI


def test_install_tree_matches_build_windows_files_output() -> None:
    for folder in ("python", "src", "loaders", "dll", "bin", "licenses"):
        assert f'File /r "${{STAGE_DIR}}\\{folder}"' in NSI


def test_launcher_and_share_tool_are_shipped() -> None:
    assert 'File "${LAUNCHER}"' in NSI
    assert 'SetOutPath "$INSTDIR\\tools"' in NSI
    assert 'File "${SHARE_SCRIPT}"' in NSI


def test_no_autostart() -> None:
    """Same choice as scripts/install.sh: no Run key, no Startup shortcut."""
    assert "CurrentVersion\\Run" not in NSI
    assert "SMSTARTUP" not in NSI


def test_share_mode_page_offers_guest_and_password() -> None:
    assert "NSD_CreateRadioButton" in NSI
    assert "Guest" in NSI and "Password" in NSI
    assert 'StrCpy $ShareMode "guest"' in NSI
    assert 'StrCpy $ShareMode "password"' in NSI


def test_password_mismatch_and_empty_are_rejected() -> None:
    start = NSI.index("Function ShareModePageLeave")
    leave = NSI[start : NSI.index("FunctionEnd", start)]
    assert '$SharePassword == ""' in leave and "Abort" in leave
    assert "$SharePassword != $SharePasswordConfirm" in leave


def test_password_never_reaches_a_command_line() -> None:
    """Written to a file and piped in (the password would otherwise show in the
    process list, e.g. Task Manager's command-line column)."""
    write_block = SHARE_SECTION[SHARE_SECTION.index("FileOpen") : SHARE_SECTION.index("FileClose")]
    assert "$SharePassword" in write_block
    run_block = SHARE_SECTION[SHARE_SECTION.index("FileClose") :]
    assert "$SharePassword" not in run_block
    assert '< "$PLUGINSDIR\\spinema-share-password.txt"' in run_block
    assert 'Delete "$PLUGINSDIR\\spinema-share-password.txt"' in run_block


def test_share_tool_runs_with_the_64_bit_powershell() -> None:
    """#236's note on #232: a 32-bit PowerShell (NSIS is 32-bit) has no
    LocalAccounts module and keeps its state under WOW6432Node."""
    assert "!define POWERSHELL" in NSI
    assert "sysnative\\WindowsPowerShell\\v1.0\\powershell.exe" in NSI
    # the uninstaller's own call, not only the shortcut and the install-time one
    assert UNINSTALL_SECTION.count("sysnative") + NSI.count("${POWERSHELL}") >= 2


def test_share_folder_grants_users_modify() -> None:
    assert "icacls" in SHARE_SECTION and "*S-1-5-32-545:(OI)(CI)M" in SHARE_SECTION


def test_winfsp_installed_silently_only_when_missing() -> None:
    section = NSI[NSI.index('Section "WinFsp"') : NSI.index('Section "Share"')]
    assert 'ReadRegStr $0 HKLM "SOFTWARE\\WinFsp" "InstallDir"' in section
    assert '$0 == ""' in section
    assert "/quiet /norestart" in section


def test_winfsp_is_left_on_uninstall() -> None:
    assert "winfsp" not in UNINSTALL_SECTION.lower()


def test_firewall_rule_for_dlna_on_the_private_profile() -> None:
    assert "profile=private" in FIREWALL_SECTION
    assert "${DLNA_PORT}" in FIREWALL_SECTION
    assert "!define DLNA_PORT 8201" in NSI
    assert 'name="${FIREWALL_RULE}"' in FIREWALL_SECTION


def test_uninstaller_removes_the_share_and_the_firewall_rule_but_not_the_files_first() -> None:
    assert "netsh advfirewall firewall delete rule" in UNINSTALL_SECTION
    assert 'spinema-share.ps1" remove' in UNINSTALL_SECTION


def test_uninstaller_calls_remove_before_deleting_its_state_key() -> None:
    """spinema-share.ps1 keeps what it must undo under HKLM\\SOFTWARE\\Spinema:
    deleting the key first would lose it (#236's note on #232)."""
    remove_at = UNINSTALL_SECTION.index('spinema-share.ps1" remove')
    delete_key_at = UNINSTALL_SECTION.index('DeleteRegKey HKLM "SOFTWARE\\Spinema"')
    assert remove_at < delete_key_at


def test_uninstaller_removes_every_installed_folder() -> None:
    for folder in ("python", "src", "loaders", "dll", "bin", "licenses", "tools", "share"):
        assert f'RMDir /r "$INSTDIR\\{folder}"' in UNINSTALL_SECTION


def test_build_script_requires_makensis_and_pins_winfsp() -> None:
    assert "command -v makensis" in BUILD
    assert re.search(r"^WINFSP_SHA256=[0-9a-f]{64}$", BUILD, re.MULTILINE)
    assert "sha256sum -c" in BUILD
    assert "build-windows-files.sh" in BUILD


def test_build_script_passes_every_required_define() -> None:
    for name in DEFINES:
        assert f"-D{name}=" in BUILD
