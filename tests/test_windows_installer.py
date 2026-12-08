"""The Windows installer (#232): NSIS script and build wrapper, checked without
running them (makensis and a Windows machine are not available in the unit tests)."""
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
NSI = (ROOT / "scripts/windows/spinema-installer.nsi").read_text(encoding="utf-8")
BUILD = (ROOT / "scripts/build-windows-installer.sh").read_text(encoding="utf-8")
SHARE_SECTION = NSI[NSI.index('Section "Share"') : NSI.index('Section "Firewall"')]
UNINSTALL_SECTION = NSI[NSI.index('Section "Uninstall"') :]
MAIN_SECTION = NSI[NSI.index('Section "Spinema" SecMain') : NSI.index('Section "WinFsp"')]
DECRYPTION_PAGE = NSI[NSI.index("Function DecryptionPageCreate") : NSI.index('Section "Spinema"')]
FIREWALL_SECTION = NSI[
    NSI.index('Section "Firewall" SecFirewall') : NSI.index('Section "Uninstall"')
]
DEFINES = ("STAGE_DIR", "LAUNCHER", "SHARE_SCRIPT", "GET_DVDCSS_SCRIPT",
           "LICENSE_FILE",
           "WINFSP_MSI", "VERSION", "OUT_FILE")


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


def test_libdvdcss_downloader_is_shipped_in_tools() -> None:
    """libdvdcss is not shipped (same line as the .deb): the tool that gets it on
    request is, next to the share tool."""
    tools = MAIN_SECTION.index('SetOutPath "$INSTDIR\\tools"')
    assert MAIN_SECTION.index('File "${GET_DVDCSS_SCRIPT}"') > tools
    assert MAIN_SECTION.index('File "${GET_DVDCSS_SCRIPT}"') < MAIN_SECTION.index(
        'SetOutPath "$INSTDIR"', tools)


def test_shortcuts_needing_admin_are_flagged_run_as_administrator() -> None:
    """NSIS (32-bit) has no CreateShortcut switch for it: the flag is the .lnk's
    LinkFlags RunAsUser bit (0x2000, i.e. 0x20 in the byte at offset 0x15), set
    by one macro after each shortcut whose program writes under HKLM or Program
    Files (a non-elevated spinema-share.ps1 refuses; python.exe gets Access denied)."""
    start = NSI.index("!macro SetRunAsAdminShortcut")
    macro = NSI[start : NSI.index("!macroend", start)]
    for instruction in ("FileSeek $9 0x15 SET", "FileReadByte $9 $8", "IntOp $8 $8 | 0x20",
                        "FileWriteByte $9 $8"):
        assert instruction in macro
    assert NSI.count("FileWriteByte") == 1   # nobody else writes it
    flagged = [
        NSI[m.end() : NSI.index("\n", m.end())]
        for m in re.finditer(r"!insertmacro SetRunAsAdminShortcut ", NSI)
    ]
    assert flagged == [
        '"$SMPROGRAMS\\Spinema\\Spinema - share.lnk"',
        '"$SMPROGRAMS\\Spinema\\Spinema - get libdvdcss.lnk"',
    ]
    for shortcut in ("Spinema - share.lnk", "Spinema - get libdvdcss.lnk"):
        created = NSI.index(f'CreateShortcut "$SMPROGRAMS\\Spinema\\{shortcut}"')
        assert created < NSI.index(f'SetRunAsAdminShortcut "$SMPROGRAMS\\Spinema\\{shortcut}"')


def test_get_libdvdcss_shortcut_runs_the_downloader_with_the_embedded_python() -> None:
    start = NSI.index('CreateShortcut "$SMPROGRAMS\\Spinema\\Spinema - get libdvdcss.lnk"')
    shortcut = NSI[start : NSI.index("!insertmacro", start)]
    assert '"$INSTDIR\\python\\python.exe"' in shortcut
    assert "'\"$INSTDIR\\tools\\get-libdvdcss.py\"'" in shortcut


def test_finish_page_offers_the_download_unchecked() -> None:
    """MUI_FINISHPAGE_RUN, cleared by default: libdvdcss comes only when asked.
    The installer is elevated, so the downloader gets no second UAC prompt."""
    start = NSI.index("!define MUI_FINISHPAGE_RUN ")
    finish = NSI[start : NSI.index("!insertmacro MUI_PAGE_FINISH")]
    assert '!define MUI_FINISHPAGE_RUN "$INSTDIR\\python\\python.exe"' in finish
    # the script's quotes are $\": MUI2 puts the parameters inside its own Exec "..."
    assert (r"""!define MUI_FINISHPAGE_RUN_PARAMETERS '$\"$INSTDIR\tools\get-libdvdcss.py$\"'"""
            in finish)
    assert "!define MUI_FINISHPAGE_RUN_NOTCHECKED" in finish
    assert ('!define MUI_FINISHPAGE_RUN_TEXT "Download libdvdcss now (encrypted DVDs)"'
            in finish)


def test_decryption_page_points_to_the_downloader() -> None:
    """No more "put the DLL next to spinema.cmd" (it goes next to python.exe now);
    the KEYDB sentence stays."""
    assert "next to spinema.cmd" not in NSI
    assert "%APPDATA%\\aacs\\KEYDB.cfg" in DECRYPTION_PAGE
    assert "Spinema - get libdvdcss" in DECRYPTION_PAGE
    assert "not included" in DECRYPTION_PAGE and "MSYS2" in DECRYPTION_PAGE


def test_no_run_key() -> None:
    """At logon only through the Startup shortcut the user opts into (below)."""
    assert "CurrentVersion\\Run" not in NSI


PAGE = NSI[NSI.index("Function ShareModePageCreate") : NSI.index("Function ShareModePageLeave")]


def test_share_mode_page_offers_follow_guest_and_password() -> None:
    for mode in ("follow", "guest", "password"):
        assert f'StrCpy $ShareMode "{mode}"' in NSI
    assert "Keep this PC's sharing as it is" in PAGE


def test_share_page_reads_the_pcs_sharing_first() -> None:
    """The page follows the PC's current mode (#232): the tool, unpacked to the plugins
    folder (the files are not installed yet), says it."""
    assert "/oname=$PLUGINSDIR\\spinema-share.ps1" in PAGE
    assert 'spinema-share.ps1" probe' in PAGE


def test_follow_is_the_default_and_the_silent_choice() -> None:
    """The least change: nothing of the PC's settings (a silent install never asks)."""
    start = NSI.index("Function .onInit")
    init = NSI[start : NSI.index("FunctionEnd", start)]
    assert 'StrCpy $ShareMode "follow"' in init
    assert "${NSD_Check} $hRadioFollow" in PAGE


def test_follow_cannot_be_chosen_with_file_sharing_off() -> None:
    assert "EnableWindow $hRadioFollow 0" in PAGE


def test_share_page_says_every_choice_changes_the_pc() -> None:
    assert "whole PC" in PAGE
    assert "no setting of this PC changes" in PAGE
    assert "In every case" in PAGE


def test_share_page_links_the_explanation() -> None:
    assert "NSD_CreateLink" in PAGE
    assert "https://github.com/suppressio/spinema/blob/main/docs/WINDOWS.md" in NSI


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


def test_firewall_rules_name_the_program() -> None:
    """A port-only rule still let Windows prompt about python.exe; the unanswered
    prompt left Block rules that win over it (seen on the VM)."""
    adds = [line for line in FIREWALL_SECTION.splitlines() if "add rule" in line]
    assert len(adds) == 2
    for line in adds:
        assert 'program="$INSTDIR\\python\\python.exe"' in line
        assert "profile=private" in line
    assert "protocol=UDP localport=${SSDP_PORT}" in FIREWALL_SECTION
    assert 'delete rule name="${FIREWALL_RULE_SSDP}"' in UNINSTALL_SECTION


def test_shortcuts_for_every_user() -> None:
    """Per machine: without it the shortcuts went to the installing admin's menu (VM)."""
    assert NSI.count("SetShellVarContext all") == 2
    assert "Function un.onInit" in NSI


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


def test_uninstall_keeps_the_firewall_rules_until_the_share_is_gone() -> None:
    """An uninstall that aborts on the share keeps the rules (no prompt, no Block rule)."""
    share = UNINSTALL_SECTION.index('spinema-share.ps1" remove')
    deletes = [i for i in range(len(UNINSTALL_SECTION))
               if UNINSTALL_SECTION.startswith("delete rule", i)]
    assert len(deletes) == 2
    assert all(i > share for i in deletes)


def test_uninstall_deletes_the_64_bit_key() -> None:
    """spinema-share.ps1 writes HKLM\\SOFTWARE\\Spinema from the 64-bit PowerShell."""
    delete = UNINSTALL_SECTION.index('DeleteRegKey HKLM "SOFTWARE\\Spinema"')
    assert "SetRegView 64" in UNINSTALL_SECTION[:delete]
    # back to the 32-bit view before the uninstall entry, which the 32-bit setup wrote there
    after = UNINSTALL_SECTION[delete:]
    assert after.index("SetRegView default") < after.index("CurrentVersion\\Uninstall\\Spinema")


def test_uninstall_leaves_the_pc_settings_unless_asked() -> None:
    """The PC's sharing settings stay as they are; restore only on an explicit yes, never
    in a silent uninstall."""
    remove = UNINSTALL_SECTION.index('spinema-share.ps1" remove')
    changes = UNINSTALL_SECTION.index('spinema-share.ps1" changes')
    restore = UNINSTALL_SECTION.index('spinema-share.ps1" restore')
    assert remove < changes < restore
    ask = UNINSTALL_SECTION[changes:restore]
    assert "MB_YESNO|MB_DEFBUTTON2" in ask and "/SD IDNO" in ask


def test_guest_is_never_preselected() -> None:
    """Guest changes the whole PC: chosen on purpose only (seen on the VM: a PC set up
    as guest before got it preselected)."""
    first_visit = PAGE[PAGE.index('${ElseIf} $R2 != "on"') : PAGE.index("StrCpy $SharePageSeen 1")]
    assert "$hRadioGuest" not in first_visit


def test_uninstall_keeps_the_record_when_changes_or_restore_fail() -> None:
    """A failed changes/restore aborts before the key goes: the original values stay."""
    changes = UNINSTALL_SECTION.index('spinema-share.ps1" changes')
    delete = UNINSTALL_SECTION.index('DeleteRegKey HKLM "SOFTWARE\\Spinema"')
    assert UNINSTALL_SECTION[changes:delete].count("Abort") == 2


def test_share_page_keeps_the_choice_on_back() -> None:
    """Back then Next shows the page again: probed once, the choice and passwords kept."""
    assert "${If} $SharePageSeen != 1" in PAGE
    assert "${NSD_SetText} $hPw1 $SharePassword" in PAGE


def test_the_choice_is_restored_only_once_made() -> None:
    """Back without Next never runs the leave function: restoring then would check the
    follow radio even where it is disabled (file sharing off), and follow then fails."""
    start = NSI.index("Function ShareModePageLeave")
    leave = NSI[start : NSI.index("Function DecryptionPageCreate")]
    assert "StrCpy $ShareChosen 1" in leave
    assert "${If} $ShareChosen == 1" in PAGE
    assert "StrCpy $ShareChosen" not in PAGE


# ---- the tray (#266) ----

def test_the_installer_ships_the_icon_and_a_tray_shortcut() -> None:
    assert 'File /r "${STAGE_DIR}\\icons"' in MAIN_SECTION
    # pythonw: no console window behind the tray
    start = NSI.index("!macro TrayShortcut")
    macro = NSI[start : NSI.index("!macroend", start)]
    # target, parameters, then the icon file: an icon given inside the parameters
    # would be one more argument of tray.py (seen on the VM), and no icon on the .lnk
    assert '"$INSTDIR\\python\\pythonw.exe"' in macro
    # the parameters, then the icon file as the argument after them
    last = macro.rstrip().splitlines()[-1].strip()
    # NSIS's quotes are those of its source: '...' around the parameters, "..." inside
    expected = chr(39) + '"$INSTDIR\\src\\tray.py"' + chr(39) + ' "$INSTDIR\\icons\\spinema.ico"'
    assert last == expected


def test_start_at_logon_is_the_users_choice() -> None:
    """Opt-in, like Linux's ~/.config/autostart: a box on a page of the installer,
    cleared by default (what a silent install gets: no Startup shortcut, no Run key)."""
    assert "CurrentVersion\\Run" not in NSI
    page = NSI[NSI.index("Function TrayPageCreate") : NSI.index("Function TrayPageLeave")]
    assert "NSD_CreateCheckbox" in page and "logon" in page
    # cleared from the start (.onInit), and so it stays in a silent install
    on_init = NSI[NSI.index("Function .onInit") : NSI.index("Function ShareModeUpdateEnabled")]
    assert "StrCpy $TrayAtLogon 0" in on_init
    assert "Page custom TrayPageCreate TrayPageLeave" in NSI
    # per machine: the Startup folder of every user
    startup = [line for line in NSI.splitlines() if "SMSTARTUP" in line]
    # one line created by the installer, one deleted by the uninstaller
    assert len(startup) == 2
    assert '!insertmacro TrayShortcut "$SMSTARTUP\\Spinema tray.lnk"' in startup[0]
    assert '!insertmacro TrayShortcut "$SMPROGRAMS\\Spinema\\Spinema tray.lnk"' in MAIN_SECTION
    assert startup[1].strip().startswith("Delete") and startup[1] in UNINSTALL_SECTION
    # only when the box was ticked
    before = NSI.index("${If} $TrayAtLogon == 1")
    assert before < NSI.index('!insertmacro TrayShortcut "$SMSTARTUP')


def test_uninstaller_removes_the_icon_folder() -> None:
    assert 'RMDir /r "$INSTDIR\\icons"' in UNINSTALL_SECTION
    assert 'RMDir /r "$INSTDIR\\tcl"' in UNINSTALL_SECTION
