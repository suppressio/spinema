; Spinema's Windows installer (#107, #232). Built with makensis, on Linux or
; Windows, by scripts/build-windows-installer.sh, which passes every path
; below with /D and does the pinning (WinFsp's sha256) and the staging
; (scripts/build-windows-files.sh's tree). Per machine, as admin.
;
; What it installs, in C:\Program Files\Spinema:
;   python\, src\, loaders\, icons\, tcl\, dll\, bin\, licenses\   scripts/build-windows-files.sh's tree
;   spinema.cmd                                      launcher (bin\ first on PATH)
;   tools\spinema-share.ps1                          share tool (#234, #236)
;   tools\get-libdvdcss.py                           libdvdcss, on the user's request only (#232)
;   share\                                            Modify for the users; spinema mounts
;                                                      Disks inside it (osplatform.py)
; plus: the WinFsp MSI, silently, when missing (checked the way mfusepy itself finds
; WinFsp: HKLM\SOFTWARE\WinFsp\InstallDir); the SMB share (its own page: keep the PC's
; sharing as it is, or switch the whole PC to guest or password); two inbound firewall rules for the DLNA server, bound to
; python.exe (TCP 8201 and UDP 1900, private profile), so that a cancelled prompt cannot leave a Block rule (docs/RESEARCH.md,
; "Windows port" section); a Start menu folder. The tray (#266): a "Spinema tray"
; shortcut (pythonw, no console, with icons\spinema.ico), and "start at logon" only
; when chosen on its page (a shortcut in the Startup folder of every user, as the
; install is per machine): opt-in, same choice as Linux.
; libdvdcss is not shipped, like the Debian package: the Start menu's "Spinema - get
; libdvdcss" and a box on the finish page run tools\get-libdvdcss.py, which downloads
; it from MSYS2 when the user says so.
;
; The required defines (see scripts/build-windows-installer.sh):
;   STAGE_DIR         scripts/build-windows-files.sh's output (python\, src\, ...)
;   LAUNCHER          scripts/windows/spinema.cmd
;   SHARE_SCRIPT      scripts/windows/spinema-share.ps1
;   GET_DVDCSS_SCRIPT scripts/windows/get-libdvdcss.py
;   LICENSE_FILE      the project's LICENSE
;   WINFSP_MSI        the pinned WinFsp .msi
;   VERSION           shown in the installer and the uninstall entry
;   OUT_FILE          the installer .exe this script writes
!ifndef STAGE_DIR | LAUNCHER | SHARE_SCRIPT | GET_DVDCSS_SCRIPT | LICENSE_FILE | WINFSP_MSI | VERSION | OUT_FILE
  !error "Missing /D: STAGE_DIR, LAUNCHER, SHARE_SCRIPT, GET_DVDCSS_SCRIPT, LICENSE_FILE, WINFSP_MSI, VERSION, OUT_FILE"
!endif

!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!include "WordFunc.nsh"

Name "Spinema"
OutFile "${OUT_FILE}"
InstallDir "$PROGRAMFILES64\Spinema"
RequestExecutionLevel admin
SetCompressor /SOLID lzma

; the 64-bit PowerShell: a 32-bit one (NSIS itself is 32-bit) has no
; LocalAccounts module and keeps its state under WOW6432Node (#236's note on #232)
!define POWERSHELL_PATH "$WINDIR\sysnative\WindowsPowerShell\v1.0\powershell.exe"
!define POWERSHELL '"${POWERSHELL_PATH}"'
!define FIREWALL_RULE "Spinema DLNA"
!define FIREWALL_RULE_SSDP "Spinema DLNA discovery"
!define DLNA_PORT 8201
!define SSDP_PORT 1900
!define WINDOWS_DOC "https://github.com/suppressio/spinema/blob/main/docs/WINDOWS.md"

Var ShareMode
Var SharePassword
Var SharePasswordConfirm
Var SharePageSeen
Var ShareChosen
Var PcMode
Var PcFiles
Var SpinemaMode
Var hRadioFollow
Var hRadioGuest
Var hRadioPassword
Var hPw1
Var hPw2
Var TrayAtLogon
Var hTrayLogon

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${LICENSE_FILE}"
!insertmacro MUI_PAGE_DIRECTORY
Page custom ShareModePageCreate ShareModePageLeave
Page custom TrayPageCreate TrayPageLeave
!insertmacro MUI_PAGE_INSTFILES
Page custom DecryptionPageCreate

; libdvdcss only when asked (#232): the box is cleared by default. The installer is
; elevated already, so python.exe gets no second UAC prompt from here. The quotes
; around the script are $\": the finish page puts the parameters inside its own
; Exec "...".
!define MUI_FINISHPAGE_RUN "$INSTDIR\python\python.exe"
!define MUI_FINISHPAGE_RUN_PARAMETERS '$\"$INSTDIR\tools\get-libdvdcss.py$\"'
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!define MUI_FINISHPAGE_RUN_TEXT "Download libdvdcss now (encrypted DVDs)"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ; per machine: the Start menu folder of every user, not the one of the admin
  ; who installs (seen on the VM: the shortcuts landed in that admin's own menu)
  SetShellVarContext all
  InitPluginsDir
  ; the least change, and what a silent install does: no setting of the PC changes
  StrCpy $ShareMode "follow"
  ; the tray at logon is not chosen until the user ticks its box
  StrCpy $TrayAtLogon 0                   ; 1 once the box is ticked (a checkbox state: 0 or 1)
FunctionEnd

Function ShareModeUpdateEnabled
  ${NSD_GetState} $hRadioPassword $0
  EnableWindow $hPw1 $0
  EnableWindow $hPw2 $0
FunctionEnd

Function ShareModeOnRadio
  Call ShareModeUpdateEnabled
FunctionEnd

Function ShareModeOpenDoc
  ExecShell "open" "${WINDOWS_DOC}"
FunctionEnd

Function ShareModePageCreate
  ; the PC's sharing now, from the tool itself: unpacked here, the files are not
  ; installed yet. "<guest|password> <on|off> <spinema's mode|none>"
  ; probed once: Back then Next shows this page again, with the choice made
  ${If} $SharePageSeen != 1
    File /oname=$PLUGINSDIR\spinema-share.ps1 "${SHARE_SCRIPT}"
    nsExec::ExecToStack '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\spinema-share.ps1" probe'
    Pop $0
    Pop $1
    ${If} $0 != 0
      StrCpy $1 "unknown off none"
    ${EndIf}
    ${WordFind} $1 " " "+1" $PcMode        ; guest | password | unknown
    ${WordFind} $1 " " "+2" $PcFiles       ; on | off
    ${WordFind} $1 " " "+3" $SpinemaMode   ; follow | guest | password | none, then a line end
    ${WordFind} $SpinemaMode "$\r" "+1" $SpinemaMode
  ${EndIf}
  StrCpy $R1 $PcMode
  StrCpy $R2 $PcFiles
  StrCpy $R3 $SpinemaMode

  ${If} $R1 == "guest"
    StrCpy $R4 "password protected sharing OFF (guests allowed)"
  ${ElseIf} $R1 == "password"
    StrCpy $R4 "password protected sharing ON"
  ${Else}
    StrCpy $R4 "could not be read"
  ${EndIf}
  !insertmacro MUI_HEADER_TEXT "Network share" \
    "This PC now: file sharing $R2 (private networks), $R4."
  nsDialogs::Create 1018
  Pop $0

  ${NSD_CreateRadioButton} 0 0u 100% 10u "Keep this PC's sharing as it is"
  Pop $hRadioFollow
  ${NSD_OnClick} $hRadioFollow ShareModeOnRadio
  ${NSD_CreateLabel} 12u 11u 95% 18u \
    "Only adds the read-only share \\PC\Spinema: no setting of this PC changes. Guests read it if this PC allows guests; otherwise devices log in with an account of this PC."
  Pop $0

  ${NSD_CreateRadioButton} 0 30u 100% 10u "Change the whole PC to guest access (no password)"
  Pop $hRadioGuest
  ${NSD_OnClick} $hRadioGuest ShareModeOnRadio
  ${NSD_CreateLabel} 12u 41u 95% 18u \
    "Turns password protected sharing off for the whole PC (Guest account on): every folder of this PC shared with Everyone becomes readable without a password."
  Pop $0

  ${NSD_CreateRadioButton} 0 60u 100% 10u "Change the whole PC to password protected sharing"
  Pop $hRadioPassword
  ${NSD_OnClick} $hRadioPassword ShareModeOnRadio
  ${NSD_CreateLabel} 12u 71u 95% 10u \
    "Guest account off; devices log in as user spinema, created for the network only."
  Pop $0
  ${NSD_CreateLabel} 12u 84u 40u 10u "Password:"
  Pop $0
  ${NSD_CreatePassword} 54u 82u 80u 12u ""
  Pop $hPw1
  ${NSD_CreateLabel} 142u 84u 35u 10u "Confirm:"
  Pop $0
  ${NSD_CreatePassword} 180u 82u 80u 12u ""
  Pop $hPw2

  ${NSD_CreateLabel} 0 98u 100% 26u \
    "The two changes also turn file sharing on (private networks). In every case \\PC\Spinema is read only and Spinema's media server (DLNA) is allowed through the firewall on private networks."
  Pop $0
  ${NSD_CreateLink} 0 126u 50% 10u "What this changes, and how to undo it"
  Pop $0
  ${NSD_OnClick} $0 ShareModeOpenDoc
  ${NSD_CreateLabel} 50% 126u 50% 10u "Change it later: Start menu, Spinema - share"
  Pop $0

  ; follow needs file sharing on. Guest is never preselected: it changes the whole
  ; PC, so it is chosen on purpose; password is, where Spinema already uses it.
  ${If} $R2 != "on"
    EnableWindow $hRadioFollow 0
  ${EndIf}
  ${If} $ShareChosen == 1
    ; back on this page after Next: the choice made, and the passwords typed
    ${NSD_SetText} $hPw1 $SharePassword
    ${NSD_SetText} $hPw2 $SharePasswordConfirm
    ${If} $ShareMode == "password"
      ${NSD_Check} $hRadioPassword
    ${ElseIf} $ShareMode == "guest"
      ${NSD_Check} $hRadioGuest
    ${Else}
      ${NSD_Check} $hRadioFollow
    ${EndIf}
  ${ElseIf} $R2 != "on"
    ${NSD_Check} $hRadioPassword
  ${ElseIf} $R3 == "password"
    ${NSD_Check} $hRadioPassword
  ${Else}
    ${NSD_Check} $hRadioFollow
  ${EndIf}
  StrCpy $SharePageSeen 1
  Call ShareModeUpdateEnabled
  nsDialogs::Show
FunctionEnd

Function ShareModePageLeave
  ${NSD_GetState} $hRadioPassword $0
  ${NSD_GetState} $hRadioGuest $1
  ${If} $0 = 1
    StrCpy $ShareMode "password"
    ${NSD_GetText} $hPw1 $SharePassword
    ${NSD_GetText} $hPw2 $SharePasswordConfirm
    ${If} $SharePassword == ""
      MessageBox MB_OK "Enter a password, or choose another option."
      Abort
    ${EndIf}
    ${If} $SharePassword != $SharePasswordConfirm
      MessageBox MB_OK "The two passwords differ."
      Abort
    ${EndIf}
  ${ElseIf} $1 = 1
    StrCpy $ShareMode "guest"
  ${Else}
    StrCpy $ShareMode "follow"
  ${EndIf}
  StrCpy $ShareChosen 1
FunctionEnd

; The tray at logon: the user's choice, cleared (a silent install never runs the
; page's functions: no shortcut in Startup, and no Run key in either case).
Function TrayPageCreate
  !insertmacro MUI_HEADER_TEXT "Tray icon" "Start and stop Spinema from the notification area."
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0u 100% 36u "The installer adds Spinema tray to the Start menu: an icon next to the clock that starts and stops Spinema, ejects the disc and shows its log. Spinema itself can always be started from the Spinema shortcut, with its console."
  Pop $0
  ${NSD_CreateCheckbox} 0 42u 100% 10u "Start the tray icon at logon (every user of this PC)"
  Pop $hTrayLogon
  ${NSD_SetState} $hTrayLogon $TrayAtLogon
  nsDialogs::Show
FunctionEnd

Function TrayPageLeave
  ${NSD_GetState} $hTrayLogon $TrayAtLogon
FunctionEnd

Function DecryptionPageCreate
  !insertmacro MUI_HEADER_TEXT "Decryption" "Spinema ships no keys and no libdvdcss."
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0u 100% 24u "Commercial Blu-rays need a decryption key database for libaacs: put yours at$\r$\n%APPDATA%\aacs\KEYDB.cfg"
  Pop $0
  ${NSD_CreateLabel} 0 30u 100% 36u "Encrypted DVDs (CSS) need libdvdcss, which is not included: Spinema - get libdvdcss, in the Start menu, downloads it from MSYS2 when you choose to, into the python folder (where libdvdread looks for it)."
  Pop $0
  nsDialogs::Show
FunctionEnd

; Flags a shortcut "Run as administrator". NSIS itself is 32-bit and has no
; CreateShortcut switch for it: the flag is a bit of the .lnk file, ShellLink's
; LinkFlags RunAsUser (0x2000, i.e. 0x20 in the byte at offset 0x15), so the byte is
; read, OR-ed and written back. For the two shortcuts whose program writes under
; HKLM or Program Files: spinema-share.ps1 refuses a non-elevated run, and
; python.exe would get Access denied in the install folder.
!macro SetRunAsAdminShortcut shortcut
  FileOpen $9 "${shortcut}" a
  FileSeek $9 0x15 SET
  FileReadByte $9 $8
  IntOp $8 $8 | 0x20
  FileSeek $9 0x15 SET
  FileWriteByte $9 $8
  FileClose $9
!macroend

Section "Spinema" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "${STAGE_DIR}\python"
  File /r "${STAGE_DIR}\src"
  File /r "${STAGE_DIR}\loaders"
  File /r "${STAGE_DIR}\icons"
  File /r "${STAGE_DIR}\tcl"
  File /r "${STAGE_DIR}\dll"
  File /r "${STAGE_DIR}\bin"
  File /r "${STAGE_DIR}\licenses"
  File "${LAUNCHER}"
  SetOutPath "$INSTDIR\tools"
  File "${SHARE_SCRIPT}"
  File "${GET_DVDCSS_SCRIPT}"
  SetOutPath "$INSTDIR"

  CreateDirectory "$SMPROGRAMS\Spinema"
  CreateShortcut "$SMPROGRAMS\Spinema\Spinema.lnk" "$INSTDIR\spinema.cmd"
  ; -NoExit: status alone would flash and close; this leaves the window open on
    ; The tray (#266): pythonw, so no console window; its icon, every size in the .ico
  ; (CreateShortcut: target, parameters, then the icon file of its own)
  !macro TrayShortcut shortcut
    CreateShortcut "${shortcut}" "$INSTDIR\python\pythonw.exe" \
      '"$INSTDIR\src\tray.py"' "$INSTDIR\icons\spinema.ico"
  !macroend
  !insertmacro TrayShortcut "$SMPROGRAMS\Spinema\Spinema tray.lnk"
  ${If} $TrayAtLogon == 1
    !insertmacro TrayShortcut "$SMSTARTUP\Spinema tray.lnk"
  ${EndIf}
  ; -NoExit: status alone would flash and close; this leaves the window open on
  CreateShortcut "$SMPROGRAMS\Spinema\Spinema - share.lnk" ${POWERSHELL} \
    '-NoProfile -NoExit -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" status'
  !insertmacro SetRunAsAdminShortcut "$SMPROGRAMS\Spinema\Spinema - share.lnk"
  ; libdvdcss is never shipped: this asks, then downloads it from MSYS2 (#232)
  CreateShortcut "$SMPROGRAMS\Spinema\Spinema - get libdvdcss.lnk" "$INSTDIR\python\python.exe" \
    '"$INSTDIR\tools\get-libdvdcss.py"'
  !insertmacro SetRunAsAdminShortcut "$SMPROGRAMS\Spinema\Spinema - get libdvdcss.lnk"
  CreateShortcut "$SMPROGRAMS\Spinema\Uninstall Spinema.lnk" "$INSTDIR\Uninstall.exe"

  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "DisplayName" "Spinema"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "DisplayVersion" "${VERSION}"
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "NoModify" 1
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema" "NoRepair" 1
SectionEnd

Section "WinFsp" SecWinFsp
  ReadRegStr $0 HKLM "SOFTWARE\WinFsp" "InstallDir"
  ${If} $0 == ""
    SetOutPath "$PLUGINSDIR"
    File /oname=WinFsp.msi "${WINFSP_MSI}"
    ExecWait '"msiexec" /i "$PLUGINSDIR\WinFsp.msi" /quiet /norestart' $0
    Delete "$PLUGINSDIR\WinFsp.msi"
    ; 3010: installed, a reboot is only pending (ERROR_SUCCESS_REBOOT_REQUIRED)
    ${If} $0 != 0
    ${AndIf} $0 != 3010
      MessageBox MB_OK "Installing WinFsp failed (msiexec exit code $0). Install it yourself from https://winfsp.dev, then run this installer again."
      Abort
    ${EndIf}
  ${EndIf}
SectionEnd

Section "Share" SecShare
  CreateDirectory "$INSTDIR\share"
  ; Users: Modify (BUILTIN\Users, S-1-5-32-545) - spinema itself mounts Disks here
  nsExec::ExecToLog 'icacls "$INSTDIR\share" /grant *S-1-5-32-545:(OI)(CI)M'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK "Setting up the share failed (icacls exit code $0). Try again later from the Start menu (Spinema - share)."
    Goto ShareDone
  ${EndIf}

  ${If} $ShareMode == "password"
    FileOpen $1 "$PLUGINSDIR\spinema-share-password.txt" w
    FileWrite $1 "$SharePassword$\r$\n"
    FileClose $1
    ; cmd.exe /c strips exactly one leading/trailing quote from its argument (its
    ; documented "old behaviour"): the whole line needs an extra pair, since
    ; redirection (<) only works through a shell, unlike the other nsExec calls here
    nsExec::ExecToLog 'cmd.exe /c ""${POWERSHELL_PATH}" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" password < "$PLUGINSDIR\spinema-share-password.txt""'
    Pop $0
    Delete "$PLUGINSDIR\spinema-share-password.txt"
  ${Else}
    ; follow or guest
    nsExec::ExecToLog '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" $ShareMode'
    Pop $0
  ${EndIf}
  ${If} $0 != 0
    MessageBox MB_OK "Setting up the share failed (exit code $0; with file sharing off this PC cannot keep its sharing as it is). Try again later from the Start menu (Spinema - share)." /SD IDOK
  ${EndIf}
  ShareDone:
SectionEnd

Section "Firewall" SecFirewall
  ; Bound to python.exe, not only to the port: Windows asks about a program that
  ; listens when no rule names that program, and a prompt nobody answers leaves
  ; Block rules for python.exe, which win over any Allow rule. Seen on the VM with
  ; a port-only rule: two "Python" Block rules, DLNA unreachable; with these, no
  ; prompt and the port answers. UDP 1900: SSDP discovery (M-SEARCH from players).
  ; Cleared first: netsh does not deduplicate by name, and running this installer
  ; again (repair, over an existing install) must not pile up repeated rules
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  Pop $0
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE_SSDP}"'
  Pop $0
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="${FIREWALL_RULE}" dir=in action=allow program="$INSTDIR\python\python.exe" protocol=TCP localport=${DLNA_PORT} profile=private'
  Pop $0
  ${If} $0 = 0
    nsExec::ExecToLog 'netsh advfirewall firewall add rule name="${FIREWALL_RULE_SSDP}" dir=in action=allow program="$INSTDIR\python\python.exe" protocol=UDP localport=${SSDP_PORT} profile=private'
    Pop $0
  ${EndIf}
  ${If} $0 != 0
    MessageBox MB_OK "Adding the firewall rule failed (exit code $0). DLNA players may get a Windows Firewall prompt the first time."
  ${EndIf}
SectionEnd

Function un.onInit
  SetShellVarContext all
FunctionEnd

Section "Uninstall"
  ; The share and the user "spinema" go; the PC's sharing settings stay as they are
  ; unless the user says otherwise (#232). spinema-share.ps1 keeps their values from
  ; before Spinema under HKLM\SOFTWARE\Spinema: "remove" first, the key last, and only
  ; on success, or that record is lost.
  nsExec::ExecToLog '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" remove'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK "Removing the share failed (exit code $0). Run $INSTDIR\tools\spinema-share.ps1 remove by hand (as administrator), then uninstall again." /SD IDOK
    Abort
  ${EndIf}
  nsExec::ExecToStack '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" changes'
  Pop $0
  Pop $1
  ; a failure keeps the record of the original values: abort before the key goes
  ${If} $0 != 0
    MessageBox MB_OK "Reading what Spinema changed on this PC failed (exit code $0). Run $INSTDIR\tools\spinema-share.ps1 changes by hand (as administrator), then uninstall again." /SD IDOK
    Abort
  ${EndIf}
  ${If} $1 != ""
  ${AndIf} $1 != "$\r$\n"
    MessageBox MB_YESNO|MB_DEFBUTTON2 "Spinema changed this PC's sharing settings: $1$\r$\nPut them back as they were before Spinema?" /SD IDNO IDNO KeepPcSettings
    nsExec::ExecToLog '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" restore'
    Pop $0
    ${If} $0 != 0
      MessageBox MB_OK "Putting the settings back failed (exit code $0). Run $INSTDIR\tools\spinema-share.ps1 restore by hand (as administrator), then uninstall again." /SD IDOK
      Abort
    ${EndIf}
  ${EndIf}
  KeepPcSettings:
  ; the 64-bit view: the tool runs in the 64-bit PowerShell, NSIS is 32-bit and
  ; would otherwise delete WOW6432Node\Spinema, leaving the real key behind
  SetRegView 64
  DeleteRegKey HKLM "SOFTWARE\Spinema"
  SetRegView default

  ; after the share: an uninstall aborted above keeps Spinema with its rules, or
  ; the next DLNA start would prompt again and leave Block rules
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  Pop $0
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE_SSDP}"'
  Pop $0

  RMDir /r "$INSTDIR\python"   ; with libdvdcss-2.dll, if the user got it
  RMDir /r "$INSTDIR\src"
  RMDir /r "$INSTDIR\loaders"
  RMDir /r "$INSTDIR\icons"
  RMDir /r "$INSTDIR\tcl"
  RMDir /r "$INSTDIR\dll"
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\licenses"   ; with libdvdcss's licence
  RMDir /r "$INSTDIR\tools"
  RMDir /r "$INSTDIR\share"
  Delete "$INSTDIR\spinema.cmd"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  RMDir /r "$SMPROGRAMS\Spinema"
  Delete "$SMSTARTUP\Spinema tray.lnk"
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema"
SectionEnd
