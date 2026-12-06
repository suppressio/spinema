; Spinema's Windows installer (#107, #232). Built with makensis, on Linux or
; Windows, by scripts/build-windows-installer.sh, which passes every path
; below with /D and does the pinning (WinFsp's sha256) and the staging
; (scripts/build-windows-files.sh's tree). Per machine, as admin.
;
; What it installs, in C:\Program Files\Spinema:
;   python\, src\, loaders\, dll\, bin\, licenses\   scripts/build-windows-files.sh's tree
;   spinema.cmd                                      launcher (bin\ first on PATH)
;   tools\spinema-share.ps1                          share tool (#234, #236)
;   share\                                            Modify for the users; spinema mounts
;                                                      Disks inside it (osplatform.py)
; plus: the WinFsp MSI, silently, when missing (checked the way mfusepy itself finds
; WinFsp: HKLM\SOFTWARE\WinFsp\InstallDir); the SMB share (guest or password, asked on
; its own page); an inbound firewall rule for the DLNA server (TCP 8201, private
; profile), so that a cancelled prompt cannot leave a Block rule (docs/RESEARCH.md,
; "Windows port" section); a Start menu folder, no autostart (same choice as Linux).
;
; The required defines (see scripts/build-windows-installer.sh):
;   STAGE_DIR     scripts/build-windows-files.sh's output (python\, src\, ...)
;   LAUNCHER      scripts/windows/spinema.cmd
;   SHARE_SCRIPT  scripts/windows/spinema-share.ps1
;   LICENSE_FILE  the project's LICENSE
;   WINFSP_MSI    the pinned WinFsp .msi
;   VERSION       shown in the installer and the uninstall entry
;   OUT_FILE      the installer .exe this script writes
!ifndef STAGE_DIR | LAUNCHER | SHARE_SCRIPT | LICENSE_FILE | WINFSP_MSI | VERSION | OUT_FILE
  !error "Missing /D: STAGE_DIR, LAUNCHER, SHARE_SCRIPT, LICENSE_FILE, WINFSP_MSI, VERSION, OUT_FILE"
!endif

!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"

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
!define DLNA_PORT 8201

Var ShareMode
Var SharePassword
Var SharePasswordConfirm
Var hRadioGuest
Var hRadioPassword
Var hPw1
Var hPw2

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${LICENSE_FILE}"
!insertmacro MUI_PAGE_DIRECTORY
Page custom ShareModePageCreate ShareModePageLeave
!insertmacro MUI_PAGE_INSTFILES
Page custom DecryptionPageCreate
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function .onInit
  InitPluginsDir
  StrCpy $ShareMode "guest"
FunctionEnd

Function ShareModeUpdateEnabled
  ${NSD_GetState} $hRadioPassword $0
  EnableWindow $hPw1 $0
  EnableWindow $hPw2 $0
FunctionEnd

Function ShareModeOnRadio
  Call ShareModeUpdateEnabled
FunctionEnd

Function ShareModePageCreate
  !insertmacro MUI_HEADER_TEXT "Network share" \
    "Other devices on your network read the Spinema share as guest, or with a password."
  nsDialogs::Create 1018
  Pop $0

  ${NSD_CreateRadioButton} 0 0u 100% 12u \
    "Guest (no password: anyone on this network can read the share)"
  Pop $hRadioGuest
  ${NSD_OnClick} $hRadioGuest ShareModeOnRadio

  ${NSD_CreateRadioButton} 0 16u 100% 12u \
    "Password (only someone who knows it can read the share)"
  Pop $hRadioPassword
  ${NSD_OnClick} $hRadioPassword ShareModeOnRadio

  ${NSD_CreateLabel} 12u 34u 55u 12u "Password:"
  Pop $0
  ${NSD_CreatePassword} 70u 32u 100u 12u ""
  Pop $hPw1

  ${NSD_CreateLabel} 12u 50u 55u 12u "Confirm:"
  Pop $0
  ${NSD_CreatePassword} 70u 48u 100u 12u ""
  Pop $hPw2

  ${NSD_Check} $hRadioGuest
  Call ShareModeUpdateEnabled
  nsDialogs::Show
FunctionEnd

Function ShareModePageLeave
  ${NSD_GetState} $hRadioPassword $0
  ${If} $0 = 1
    StrCpy $ShareMode "password"
    ${NSD_GetText} $hPw1 $SharePassword
    ${NSD_GetText} $hPw2 $SharePasswordConfirm
    ${If} $SharePassword == ""
      MessageBox MB_OK "Enter a password, or choose Guest."
      Abort
    ${EndIf}
    ${If} $SharePassword != $SharePasswordConfirm
      MessageBox MB_OK "The two passwords differ."
      Abort
    ${EndIf}
  ${Else}
    StrCpy $ShareMode "guest"
  ${EndIf}
FunctionEnd

Function DecryptionPageCreate
  !insertmacro MUI_HEADER_TEXT "Decryption" "Spinema ships no keys and no libdvdcss."
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0u 100% 24u "Commercial Blu-rays need a decryption key database for libaacs: put yours at$\r$\n%APPDATA%\aacs\KEYDB.cfg"
  Pop $0
  ${NSD_CreateLabel} 0 30u 100% 36u "Encrypted DVDs (CSS) need libdvdcss, not included here (the same choice as the Debian package): get libdvdcss-2.dll and put it next to spinema.cmd, or anywhere already on PATH. See the project's README (Decryption) for where to get it."
  Pop $0
  nsDialogs::Show
FunctionEnd

Section "Spinema" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "${STAGE_DIR}\python"
  File /r "${STAGE_DIR}\src"
  File /r "${STAGE_DIR}\loaders"
  File /r "${STAGE_DIR}\dll"
  File /r "${STAGE_DIR}\bin"
  File /r "${STAGE_DIR}\licenses"
  File "${LAUNCHER}"
  SetOutPath "$INSTDIR\tools"
  File "${SHARE_SCRIPT}"
  SetOutPath "$INSTDIR"

  CreateDirectory "$SMPROGRAMS\Spinema"
  CreateShortcut "$SMPROGRAMS\Spinema\Spinema.lnk" "$INSTDIR\spinema.cmd"
  ; -NoExit: status alone would flash and close; this leaves the window open on
  ; the same (64-bit) PowerShell to run guest/password/remove by hand, as admin
  CreateShortcut "$SMPROGRAMS\Spinema\Spinema - share.lnk" ${POWERSHELL} \
    '-NoProfile -NoExit -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" status'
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
    nsExec::ExecToLog '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" guest'
    Pop $0
  ${EndIf}
  ${If} $0 != 0
    MessageBox MB_OK "Setting up the share failed (exit code $0). Try again later from the Start menu (Spinema - share)."
  ${EndIf}
  ShareDone:
SectionEnd

Section "Firewall" SecFirewall
  ; cleared first: netsh does not deduplicate by name, and running this installer
  ; again (repair, over an existing install) must not pile up repeated rules
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  Pop $0
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="${FIREWALL_RULE}" dir=in action=allow protocol=TCP localport=${DLNA_PORT} profile=private'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK "Adding the firewall rule failed (exit code $0). DLNA players may get a Windows Firewall prompt the first time."
  ${EndIf}
SectionEnd

Section "Uninstall"
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  Pop $0

  ; spinema-share.ps1 keeps what it must undo (Guest enabled, the network-logon
  ; deny entry removed) under HKLM\SOFTWARE\Spinema: "remove" first, then the key
  ; goes (#236's note on #232) - only on success, or that record is lost and
  ; those machine-wide changes can never be undone again
  nsExec::ExecToLog '${POWERSHELL} -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\tools\spinema-share.ps1" remove'
  Pop $0
  ${If} $0 == 0
    DeleteRegKey HKLM "SOFTWARE\Spinema"
  ${Else}
    MessageBox MB_OK "Removing the share failed (exit code $0). Run $INSTDIR\tools\spinema-share.ps1 remove by hand (as administrator), then uninstall again."
    Abort
  ${EndIf}

  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\src"
  RMDir /r "$INSTDIR\loaders"
  RMDir /r "$INSTDIR\dll"
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\licenses"
  RMDir /r "$INSTDIR\tools"
  RMDir /r "$INSTDIR\share"
  Delete "$INSTDIR\spinema.cmd"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  RMDir /r "$SMPROGRAMS\Spinema"
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Spinema"
SectionEnd
