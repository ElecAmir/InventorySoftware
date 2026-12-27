; ============================================================================
; Inventory Project 3.8.29 -- Inno Setup 6/7 installer script
; ============================================================================
; WHAT THIS IS
;   Per-user SELF-CONTAINED installer for Inventory Project (FastAPI +
;   uvicorn warehouse app). One setup.exe installs EVERYTHING the app
;   needs: the application tree, the bundled CPython 3.14.10 installer
;   (run silently, per-user, only when no 64-bit Python 3.14 is already
;   installed -- the offline wheels are cp314), the virtualenv, and all pip dependencies from the
;   bundled offline wheels folder -- NO internet, NO pre-installed
;   Python, NO pre-installed anything else. The user double-clicks
;   setup.exe and ends with a working app.
;
; VERSION -- ONE SOURCE OF TRUTH
;   AppVersion below is only the DEFAULT for a manual compile: it is
;   wrapped in #ifndef, and build_windows.bat reads app\version.json and
;   passes the value to ISCC with /DAppVersion=... . Before compiling by
;   hand, make sure this default and "version" in app\version.json agree
;   -- tools\build\build_windows.bat FAILS LOUDLY on a mismatch. Never let
;   setup.exe say one version while the shipped version.json says
;   another: the in-app updater compares version.json, and a mismatch
;   would confuse it.
;
; WHY %LOCALAPPDATA% AND NOT PROGRAM FILES
;   The app must WRITE inside its own tree at runtime: inventory.db
;   (SQLite, WAL mode), app\port.txt, backup folders, _updates\ and
;   _update_backups\. Program Files is read-only for a standard user,
;   so installing there would force "Run as administrator" / UAC
;   prompts on every start and would break the in-app updater (which
;   copies .py files over the tree). %LOCALAPPDATA%\InventoryProject
;   is writable by the installing user with no UAC prompt, survives
;   the updater's file-copy, and matches where the licence trial
;   markers already live (per-user AppData). Hence:
;   PrivilegesRequired=lowest, DefaultDirName={localappdata}\InventoryProject.
;   Enforced since 3.4.1: NextButtonClick in [Code] refuses any folder
;   under Program Files (see IsInProgramFiles below) -- a user who
;   browses there gets an error and stays on the directory page.
;
; ROUTE DECISION FOR 3.4.0 -- BUNDLED FULL CPython INSTALLER (i)
;   The user overrode the 3.3.0 system-Python decision: one setup.exe
;   must install everything. Three routes were weighed with evidence
;   (full notes in tools\build\README.md):
;   (i) CHOSEN -- bundle the full CPython 3.14.10 installer
;       (python-3.14.10-amd64.exe, 33,498,520 bytes, SHA-256
;       92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965)
;       and run it silently per-user when no usable Python 3.14 exists.
;       The full installer is the only route that gives a REAL Python:
;       venv, ensurepip/pip and tkinter/Tcl-Tk are all included by
;       default (python.org docs, "Using Python on Windows":
;       Include_tcltk=1, Include_pip=1; the same page says the
;       embeddable package has NEITHER Tcl/Tk NOR pip).
;   (ii) REJECTED -- embedded Python + get-pip.py + copied tkinter.
;       Re-inspected on the newest patch (python-3.14.10-embed-amd64.zip,
;       12,619,664 bytes): still NO venv, NO ensurepip, NO tkinter,
;       NO _tkinter.pyd anywhere, including inside python314.zip.
;       Bootstrapping all three by hand-copying from a full install is
;       unproven, version-fragile, and only ~21 MB smaller than (i).
;   (iii) NOT ATTEMPTED -- Nuitka-compiled exe. The 3.3.0 PoC was
;       INCONCLUSIVE (Linux build killed at the 25-minute cap at
;       407/771 modules, zero errors; Windows PoC never run), and a
;       compiled exe would ALSO force rewriting the in-app updater,
;       which today works on .py files. Route (i) works, so Nuitka
;       stays a follow-up, not this release.
;
; PREREQUISITES -- CHECKED, NOT ASSUMED (see [Code] + [Setup])
;   - Windows 10+ 64-bit: MinVersion=10.0 (CPython 3.14 needs Windows
;     10+) and ArchitecturesAllowed=x64compatible (the bundled
;     installer is amd64-only and the wheels are win_amd64-only).
;     Older / 32-bit Windows is refused by Inno Setup itself.
;   - Python 3.14, 64-bit: checked at install start ([Code]
;     FindSystemPython: registry PythonCore keys, python.exe/py on PATH,
;     then the bundled install's own per-user folder). The app itself
;     supports 3.10+, but the offline wheels are cp314 -- with another
;     version the bundled 3.14.10 installer runs so the venv matches.
;   - pip packages: NOT a prerequisite to check -- they ship as
;     wheels/ (23 .whl files, 14,950,944 bytes, Windows x64 / cp314)
;     and are installed offline by setup_venv.bat
;     (pip install --no-index --find-links wheels). No internet.
;   - Visual C++ runtime: NO separate install. Verified, not assumed:
;     the compiled wheels' .pyd files import only VCRUNTIME140.dll
;     (never MSVCP140.dll), and CPython itself ships vcruntime140.dll
;     + vcruntime140_1.dll next to python.exe (both present in the
;     inspected embeddable zip; the full installer installs the same
;     files). The already-loaded vcruntime satisfies every .pyd.
;   - Browser: assumed present (the app opens in the default browser).
;   - Port 8000-8009: a RUNTIME check, not an install check -- the
;     Control Panel / server.bat resolve a free port on first start.
;   - Disk space: setup.exe is ~50 MB (see README.md); the install
;     needs roughly that plus the installed Python (~100 MB).
;
; WHAT IS INSTALLED -- AND WHAT IS DELIBERATELY LEFT OUT
;   Included: the full application tree (app\, server.bat, client\,
;   docs\, tools\ except the items below, VERSIONING.md, the Control
;   Panel, the installer launchers, setup_venv.bat), the offline
;   wheels folder (wheels\ -> {app}\wheels, kept for later repairs),
;   and -- only for the duration of the install -- the bundled
;   Python installer (tools\build\python-3.14.10-amd64.exe -> {tmp},
;   deleteafterinstall; it is NOT left in the install tree).
;   NOT installed in a RELEASE build (ShipDatabase=0): app\inventory.db and
;     its -wal / -shm -- a fresh install starts with NO database file. The
;     app creates it on first start: lifespan() in app\main.py calls
;     migrate_database(), whose Base.metadata.create_all() creates every
;     table in a fresh (even non-existent) SQLite file, then seed_data()
;     creates the admin user and an empty AppState.
;   DEVELOPMENT builds (ShipDatabase=1, the default while the product is
;     being developed) DO ship a database: build_windows.bat takes a
;     consistent SQLite snapshot of app\inventory.db via the backup API
;     and writes tools\build\inventory.ship.db, which is installed as
;     {app}\app\inventory.db. Every install then starts with the current
;     users / parts / pallets / projects instead of an empty warehouse.
;     Pass "freshdb" to build_windows.bat (or /DShipDatabase=0 to ISCC)
;     for the release behaviour described above.
;     - __pycache__ / *.pyc -- build_windows.bat deletes them before
;       compiling; the [Files] entries below also exclude *.pyc.
;     - tests\, .git\, .pytest_cache\ -- simply no entry includes them.
;     - tools\licensing\reset_for_testing.py -- vendor test helper that
;       resets licence/trial state; must never reach a customer machine.
;       (Listed explicitly file-by-file below so it cannot slip in.)
;     - tools\seed\backups\*.db -- 32 MB of developer database backups.
;     - issued_licenses.json, any *.pem -- no such file exists in this tree
;       (verified); there is no entry that could include one. The vendor
;       private key is NEVER referenced anywhere in this script.
;   NOTE -- vendor licensing tools: tools\licensing\ is VENDOR-ONLY and is
;   deliberately NOT installed (3.5.3). The customer app needs only
;   app\licensing.py to verify a licence; keygen/generate/vendor_tool and
;   issued_licenses.json must never ship. If a vendor build ever needs them
;   on a customer machine, add them explicitly -- but the policy says no.
;
; UPGRADE SAFETY -- HOW USER DATA SURVIVES A REINSTALL
;   - app\port.txt is installed with onlyifdoesntexist: a fresh install
;     gets the default "8000"; an upgrade keeps the user's port.
;   - inventory.db is NEVER installed in a release build (ShipDatabase=0),
;     so it is never overwritten. In a development build (ShipDatabase=1)
;     it IS replaced on every install by the snapshot taken at build time:
;     that is deliberate -- the developer wants the current data in every
;     test install. Anything entered after the build is lost on the next
;     install; that is the trade-off of the development switch.
;   - venv\ is created by setup_venv.bat at install time (idempotent:
;     a healthy existing venv is left alone, so an upgrade never
;     rebuilds it or reinstalls dependencies that already work).
;   - A usable Python 3.14 is already present (registry / PATH check in [Code]).
;   - _updates\, _update_backups\ and backup folders are created by the app
;     at runtime and are not in [Files], so they are untouched.
;   - wheels\ IS re-installed on upgrade (it is part of [Files]): an
;     upgrade refreshes the offline wheels to the new release's pins,
;     which is what a later repair install needs.
;   - All other files use the default Inno behaviour (overwrite with the
;     new version). AppId is stable, so reinstalling / upgrading finds the
;     previous install folder automatically (UsePreviousAppDir).
;   - Licence/trial state lives OUTSIDE the install tree (registry +
;     ProgramData + AppData markers, licence.dat files, and the
;     license_state table inside inventory.db), so installing, upgrading
;     and even uninstalling cannot reset a trial or un-license a customer.
;   - Uninstall deliberately leaves inventory.db and all backups behind:
;     uninstalling must never destroy the user's warehouse data. Since
;     3.6.2 it DOES remove venv\ and the __pycache__ folders (created
;     environments/caches, not user data) and first stops any server
;     process running from this install folder -- a server left running
;     after uninstall kept serving from the deleted tree and looked
;     exactly like a failed uninstall. The user deletes
;     %LOCALAPPDATA%\InventoryProject by hand if they really want it gone.
;
; UPDATER COMPATIBILITY
;   The in-app updater (tools\update\installer.py) is UNTOUCHED in 3.4.0:
;   it copies .py/.html/.js/... source files over the install tree while
;   protecting inventory.db, port.txt, venv, _updates and _update_backups.
;   .whl files are NOT in its SOURCE_EXTENSIONS, so the updater never
;   copies (and never wipes) wheels/ -- the offline wheels survive every
;   in-app update. The bundled python-3.14.10-amd64.exe (.exe, also not
;   a source extension) is likewise never delivered by the updater; it
;   is install-time only. This layout keeps every app file in the same
;   relative place as the zip distribution, so zip updates keep working
;   exactly as before.
;
; NOT DONE BY THIS INSTALLER (same as today, by design)
;   - No Windows Firewall rule (per-user install has no admin rights to
;     add one). server.bat adds the rule when the server first starts
;     (needs admin); LAN access works after that, as today.
;   - No registry writes, no scheduled task. The auto-start task is still
;     created from server.bat [1], as today.
;   - Installer UI is English: Inno Setup ships no official Persian
;     translation. The app UI itself is Persian, as before.
;
; ICON (3.5.9 / 3.5.9): two icons ship next to the launchers in
;   tools\build.
;   - app.ico is the app icon converted from icon-512-v3.png (warehouse
;     + clipboard, 7 sizes 16..256). Used for the installer/uninstaller
;     (SetupIconFile, UninstallDisplayIcon) and for the Web App
;     shortcut.
;   - panel.ico (3.5.9) is the control-panel icon (warehouse + control
;     console, 9 sizes 16..256) made from the artwork the user supplied,
;     so the Control Panel shortcut and the panel window are visibly
;     different from the Web App / PWA icon.
;
; BUILD: tools\build\build_windows.bat  (ISCC.exe, Inno Setup 6.7.4 or 7.1.1)
;   Output: tools\build\output\InventoryProject-Setup-3.8.29.exe
;   This .iss is NOT compiled on Linux -- ISCC.exe is Windows-only.
; ============================================================================

#ifndef AppVersion
  #define AppVersion "3.8.29"
#endif

; ShipDatabase=1 (development default): the installer carries a snapshot of
; the developer database, so every install starts with the real data.
; ShipDatabase=0 (release): no database is installed and the app creates an
; empty one on first start. build_windows.bat sets this symbol (/D) and
; regenerates inventory.ship.db; "build_windows.bat freshdb" selects 0.
#ifndef ShipDatabase
  #define ShipDatabase "1"
#endif

[Setup]
AppId={{F1029141-E886-4486-A856-F2C368EAF320}}
AppName=Inventory Project
AppVersion={#AppVersion}
AppVerName=Inventory Project {#AppVersion}
VersionInfoVersion={#AppVersion}
UninstallDisplayName=Inventory Project {#AppVersion}
DefaultDirName={localappdata}\InventoryProject
DefaultGroupName=Inventory Project
PrivilegesRequired=lowest
UsePreviousAppDir=yes
; Always show the folder page. UsePreviousAppDir keeps the old folder
; pre-filled on an upgrade, but the user must be able to change it --
; and after an uninstall there is no previous folder, so a reinstall
; asks again instead of silently reusing a path.
DisableDirPage=no
CloseApplications=yes
ChangesAssociations=yes
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
OutputDir=output
OutputBaseFilename=InventoryProject-Setup-{#AppVersion}
; Python 3.14 needs Windows 10+ (python.org); the bundled installer is
; amd64-only and the wheels are win_amd64-only, so 32-bit Windows is
; refused here instead of failing later with a cryptic error.
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; No LicenseFile: the repo has no LICENSE file.
; 3.5.9: app.ico ships in this folder (tools\build) and is used for the
; installer, the uninstaller and the Web App shortcut. 3.5.9 added
; panel.ico for the control-panel entries (see the ICON note above).
SetupIconFile=app.ico
UninstallDisplayIcon={app}\tools\build\app.ico

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Dirs]
; 3.8.7 user data: part-image files + yearly archives. Created empty,
; never tracked, so upgrade and uninstall both leave them in place
; (like inventory.db).
Name: "{app}\media\parts"
Name: "{app}\archives"

[Tasks]
; One desktop-shortcut question for both icons (Server Control Panel
; + Web App). Before 3.5.9 there were two questions but BOTH icons
; launched the control panel -- the first one was never the web app
; its name suggested. English on purpose: this script must stay pure
; ASCII (Inno 7.0 fails on bytes invalid in the script code page).
Name: "desktopicon"; Description: "Create desktop shortcuts (Control Panel + Web App)"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; --- Bundled Python installer (install-time only) ---
; Extracted to {tmp} and deleted after install (deleteafterinstall):
; it must NOT stay in the install tree, and it is NOT delivered by the
; in-app updater (.exe is not a source extension). The build script
; (build_windows.bat) gates on its presence + SHA-256 before compiling.
Source: "python-3.14.10-amd64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
; --- Offline wheels (kept in the install tree for later repairs) ---
; 23 .whl files + README.md + SHA256SUMS.txt (see wheels\README.md).
; The updater never copies .whl files, so these survive in-app updates.
Source: "..\..\wheels\*"; DestDir: "{app}\wheels"; Flags: ignoreversion recursesubdirs createallsubdirs
; --- Application core (app\) ---
; inventory.db is driven by the ShipDatabase switch (see the header and the
; #define block above). ShipDatabase=0 (release): no database ships and the
; app creates + seeds a fresh one on first start (migrate_database +
; seed_data, app\main.py). ShipDatabase=1 (development): the snapshot that
; build_windows.bat wrote to tools\build\inventory.ship.db is installed as
; {app}\app\inventory.db, so this install starts with the developer data.
#if ShipDatabase == "1"
Source: "inventory.ship.db"; DestDir: "{app}\app"; DestName: "inventory.db"; Flags: ignoreversion
#endif
Source: "..\..\app\main.py"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\..\app\licensing.py"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\..\app\startup_banner.py"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\..\app\requirements.txt"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\..\app\version.json"; DestDir: "{app}\app"; Flags: ignoreversion
; port.txt: onlyifdoesntexist -- fresh install gets "8000", an upgrade keeps
; the user's port. skipifsourcedoesntexist: port.txt is gitignored local
; state, so a fresh clone has none; the app and server.bat both treat a
; missing file as 8000, and the build must not fail because of it.
Source: "..\..\app\port.txt"; DestDir: "{app}\app"; Flags: ignoreversion onlyifdoesntexist skipifsourcedoesntexist
; --- Frontend (explicit file list; no __pycache__ can sneak in) ---
Source: "..\..\app\frontend\index.html"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\service-worker.js"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\manifest.webmanifest"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\html2canvas.min.js"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\xlsx.full.min.js"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\README.md"; DestDir: "{app}\app\frontend"; Flags: ignoreversion
Source: "..\..\app\frontend\icons\icon-192-v3.png"; DestDir: "{app}\app\frontend\icons"; Flags: ignoreversion
Source: "..\..\app\frontend\icons\icon-512-v3.png"; DestDir: "{app}\app\frontend\icons"; Flags: ignoreversion
; 3.6.0: the bundled Vazirmatn fonts (9 .woff2) -- without this line a
; setup.exe install would have no font files and the UI would fall back
; again, exactly the bug this release fixes.
Source: "..\..\app\frontend\fonts\*"; DestDir: "{app}\app\frontend\fonts"; Flags: ignoreversion

; --- Project root ---
Source: "..\..\server.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\VERSIONING.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\docs\README.md"; DestDir: "{app}\docs"; Flags: ignoreversion

; --- LAN client ---
Source: "..\..\client\client_discover.py"; DestDir: "{app}\client"; Flags: ignoreversion
Source: "..\..\client\setup-client.bat"; DestDir: "{app}\client"; Flags: ignoreversion
Source: "..\..\client\start-client.bat"; DestDir: "{app}\client"; Flags: ignoreversion

; --- Tools: shared helpers ---
Source: "..\..\tools\check_python.py"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "..\..\tools\hash_file.py"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "..\..\tools\password\reset_password.py"; DestDir: "{app}\tools\password"; Flags: ignoreversion
Source: "..\..\tools\server_events\log_event.py"; DestDir: "{app}\tools\server_events"; Flags: ignoreversion
Source: "..\..\tools\update\installer.py"; DestDir: "{app}\tools\update"; Flags: ignoreversion
Source: "..\..\tools\server\run_server.py"; DestDir: "{app}\tools\server"; Flags: ignoreversion
Source: "..\..\tools\auto-server\install-auto-server.ps1"; DestDir: "{app}\tools\auto-server"; Flags: ignoreversion
Source: "..\..\tools\auto-server\port-cli.ps1"; DestDir: "{app}\tools\auto-server"; Flags: ignoreversion
Source: "..\..\tools\auto-server\port-lib.ps1"; DestDir: "{app}\tools\auto-server"; Flags: ignoreversion
Source: "..\..\tools\auto-server\status-server.ps1"; DestDir: "{app}\tools\auto-server"; Flags: ignoreversion
Source: "..\..\tools\auto-server\uninstall-auto-server.ps1"; DestDir: "{app}\tools\auto-server"; Flags: ignoreversion

; --- Tools: licensing (VENDOR-ONLY -- deliberately NOT installed) ---
; The customer app verifies licenses with app\licensing.py; it never
; needs the vendor tools (keygen, license generator, vendor GUI). They
; also include issued_licenses.json and private-key workflows that must
; never reach a customer machine. They stay in the source checkout only.
; reset_for_testing.py (licence/trial reset) is likewise never installed.
; The in-tree comment in 3.5.2 claiming issued_licenses.json did not
; exist was stale: it does exist in the vendor checkout, and it is not
; part of this installer.

; --- Tools: demo seed scripts (scripts + manifests only) ---
; tools\seed\backups\ (*.db, ~32 MB) is deliberately NOT installed.
Source: "..\..\tools\seed\seed_demo_electronics.py"; DestDir: "{app}\tools\seed"; Flags: ignoreversion
Source: "..\..\tools\seed\seed_demo_projects.py"; DestDir: "{app}\tools\seed"; Flags: ignoreversion
Source: "..\..\tools\seed\seed_demo_subrack.py"; DestDir: "{app}\tools\seed"; Flags: ignoreversion
Source: "..\..\tools\seed\demo_manifest.json"; DestDir: "{app}\tools\seed"; Flags: ignoreversion
Source: "..\..\tools\seed\demo_projects_manifest.json"; DestDir: "{app}\tools\seed"; Flags: ignoreversion

; --- Control Panel (Tkinter, built in parallel -- tools\control_panel\) ---
; control_panel.pyw is listed explicitly so ISCC FAILS LOUDLY if the
; parallel Control Panel work is not in the tree yet (build_windows.bat
; checks the same thing first). Any extra panel modules ship via the
; recursive entry; *.pyc is excluded and build_windows.bat also deletes
; __pycache__ folders before compiling.
Source: "..\..\tools\control_panel\control_panel.pyw"; DestDir: "{app}\tools\control_panel"; Flags: ignoreversion
Source: "..\..\tools\control_panel\*"; DestDir: "{app}\tools\control_panel"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pyc,*.pyo"

; --- Installer launchers + venv setup (shipped with the installer itself) ---
Source: "launch_control_panel.bat"; DestDir: "{app}\tools\build"; Flags: ignoreversion
Source: "open_app.bat"; DestDir: "{app}\tools\build"; Flags: ignoreversion
Source: "app.ico"; DestDir: "{app}\tools\build"; Flags: ignoreversion
Source: "panel.ico"; DestDir: "{app}\tools\build"; Flags: ignoreversion
Source: "setup_venv.bat"; DestDir: "{app}\tools\build"; Flags: ignoreversion

[InstallDelete]
; An upgrade must not keep wheels from older releases next to the new
; pins: a stale .whl can satisfy a transitive dependency with an old
; version. [Files] re-copies the current set immediately after this.
Type: files; Name: "{app}\wheels\*.whl"
; ShipDatabase=1: the shipped database replaces {app}\app\inventory.db.
; The -wal / -shm files left by the previous run belong to the OLD file;
; SQLite would try to apply that WAL to the new database, so both are
; removed first and the app recreates them on its next start.
#if ShipDatabase == "1"
Type: files; Name: "{app}\app\inventory.db-wal"
Type: files; Name: "{app}\app\inventory.db-shm"
#endif

[Icons]
; Control Panel first: it is the main entry point (start/stop server,
; open the app, run setup). The classic server.bat menu stays available.
; 3.5.9: the panel entries use panel.ico (warehouse + control console) so
; they are told apart from the Web App entry (warehouse + clipboard).
Name: "{group}\Inventory Project"; Filename: "{app}\tools\build\launch_control_panel.bat"; WorkingDir: "{app}"; IconFilename: "{app}\tools\build\panel.ico"
Name: "{group}\Inventory Project (Server Menu)"; Filename: "{app}\server.bat"; WorkingDir: "{app}"
Name: "{group}\Open Inventory Project in Browser"; Filename: "{app}\tools\build\open_app.bat"; WorkingDir: "{app}"; IconFilename: "{app}\tools\build\app.ico"
Name: "{group}\{cm:UninstallProgram,Inventory Project}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Inventory Project Control Panel"; Filename: "{app}\tools\build\launch_control_panel.bat"; WorkingDir: "{app}"; IconFilename: "{app}\tools\build\panel.ico"; Tasks: desktopicon
Name: "{autodesktop}\Inventory Project (Web App)"; Filename: "{app}\tools\build\open_app.bat"; WorkingDir: "{app}"; IconFilename: "{app}\tools\build\app.ico"; Tasks: desktopicon

[Code]
var
  NeedBundledPython: Boolean;
  PyCheckCode: String;
  InstallError: Boolean;

{ True when DirName has no entries at all. FindFirst also returns
  the '.' and '..' pseudo-entries, so they are skipped explicitly. }
function DirIsEmpty(const DirName: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := True;
  if FindFirst(DirName + '\*', FindRec) then
  begin
    if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
      Result := False;
    while Result and FindNext(FindRec) do
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        Result := False;
    FindClose(FindRec);
  end;
end;

{ 3.6.2: a server started from this install (panel -> venv python ->
  uvicorn) is a plain console process: Inno's CloseApplications /
  RestartManager cannot close it, so it survived the uninstall,
  kept serving from the deleted tree on its port, and held
  venv\Scripts\python.exe open -- the uninstall looked failed and
  every later cleanup attempt hit locked files. Stop exactly the
  python/pythonw processes that belong to the app dir (by executable
  path or by command line -- the venv launcher's child runs the
  base interpreter, so only its command line points here) before
  anything is deleted. Other Python processes are never touched:
  the name filter plus the app-dir path filter scope it to this
  install, and this PowerShell/uninstaller pair is not python*. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode, i: Integer;
  AppDir, Escaped, Cmd: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    AppDir := ExpandConstant('{app}');
    { Double single quotes for the single-quoted PowerShell strings. }
    Escaped := '';
    for i := 1 to Length(AppDir) do
      if AppDir[i] = Chr(39) then
        Escaped := Escaped + Chr(39) + Chr(39)
      else
        Escaped := Escaped + AppDir[i];
    AppDir := Escaped;
    Cmd := '-NoLogo -NoProfile -ExecutionPolicy Bypass -Command "' +
      'Get-CimInstance Win32_Process | Where-Object { $_.Name -in @(''python.exe'',''pythonw.exe'') -and ($_.ExecutablePath -like ''' + AppDir + '\*'' -or $_.CommandLine -like ''*' + AppDir + '\*'') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
    Log('Stopping server processes of ' + ExpandConstant('{app}'));
    if Exec('powershell.exe', Cmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      Log('Server stop done, PowerShell exit code ' + IntToStr(ResultCode))
    else
      Log('Could not run PowerShell to stop the server');
    Sleep(1500);
  end
  { [UninstallDelete] runs BEFORE the tracked files are removed, so
    it cannot take the now-empty directories with it: Inno leaves
    an empty app\ (and the install dir itself) behind. After the deletion,
    rmdir exactly the dirs that are empty then -- rmdir fails
    harmlessly on a non-empty dir, so a release install's kept
    inventory.db (and its -wal/-shm) is never touched. }
  else if CurUninstallStep = usPostUninstall then
  begin
    AppDir := ExpandConstant('{app}');
    Log('Post-uninstall: app empty=' + IntToStr(Ord(DirIsEmpty(AppDir + '\app'))) +
        ', root empty=' + IntToStr(Ord(DirIsEmpty(AppDir))));
    if DirIsEmpty(AppDir + '\app') then
      if Exec('cmd.exe', '/c rmdir "' + AppDir + '\app"', '',
              SW_HIDE, ewWaitUntilTerminated, ResultCode) then
        Log('rmdir app ok, code ' + IntToStr(ResultCode));
    if DirIsEmpty(AppDir + '\tools\control_panel') then
      Exec('cmd.exe', '/c rmdir "' + AppDir + '\tools\control_panel"', '',
           SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if DirIsEmpty(AppDir + '\tools') then
      Exec('cmd.exe', '/c rmdir "' + AppDir + '\tools"', '',
           SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if DirIsEmpty(AppDir) then
      if Exec('cmd.exe', '/c rmdir "' + AppDir + '"', '',
              SW_HIDE, ewWaitUntilTerminated, ResultCode) then
        Log('rmdir root ok, code ' + IntToStr(ResultCode));
  end;
end;

{ Silent installs suppress the RaiseException message box and then
  continue with exit code 0 ("Defaulting to OK for suppressed message
  box"). This makes a failed venv check visible to automation and to the
  caller even in /VERYSILENT mode. }
function GetCustomSetupExitCode(): Integer;
begin
  if InstallError then
    Result := 1
  else
    Result := 0;
end;

{ True when ExePath is a usable interpreter: 3.14, 64-bit (the wheels
  are cp314 / win_amd64). Args is '' for python.exe or '-3' for the py
  launcher. The check runs the same Python code in every candidate, so an
  older, newer or 32-bit Python is never accepted here. }
function PythonIsUsable(const ExePath, Args: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if not FileExists(ExePath) then
    Exit;
  if Exec(ExePath, Args + ' -c "' + PyCheckCode + '"', '',
          SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

function FindSystemPython(): Boolean;
var
  Minor: Integer;
  InstallPath, ExePath: String;
  Bases: array of String;
  i: Integer;
begin
  Result := False;
  { 1) Registry: a real CPython install registers
    SOFTWARE\Python\PythonCore\3.<minor>\InstallPath (default value =
    the install folder). Loop 3.10..3.30 so a future 3.15+ is seen, but
    PythonIsUsable only accepts 3.14 (cp314 wheels). A launcher-only
    install registers no such key; step 2 below covers it through PATH. }
  for Minor := 10 to 30 do
  begin
    if RegQueryStringValue(HKEY_CURRENT_USER, 'SOFTWARE\Python\PythonCore\3.' + IntToStr(Minor) + '\InstallPath', '', InstallPath) or
       RegQueryStringValue(HKEY_LOCAL_MACHINE, 'SOFTWARE\Python\PythonCore\3.' + IntToStr(Minor) + '\InstallPath', '', InstallPath) then
    begin
      ExePath := AddBackslash(InstallPath) + 'python.exe';
      if PythonIsUsable(ExePath, '') then
      begin
        Log('Found Python in the registry: ' + ExePath);
        Result := True;
        Exit;
      end;
    end;
  end;
  { 2) PATH: python.exe, then the py launcher (`py -3`). A launcher-only
    install has no registry key but works fine, and setup_venv.bat can use
    it too -- don't force a second Python install on top of it. }
  ExePath := FileSearch('python.exe', GetEnv('PATH'));
  if (ExePath <> '') and PythonIsUsable(ExePath, '') then
  begin
    Log('Found python.exe on PATH: ' + ExePath);
    Result := True;
    Exit;
  end;
  ExePath := FileSearch('py.exe', GetEnv('PATH'));
  if (ExePath <> '') and PythonIsUsable(ExePath, '-3') then
  begin
    Log('Found the py launcher on PATH: ' + ExePath);
    Result := True;
    Exit;
  end;
  { 3) The bundled install's own per-user folders (a previous install of
    this very setup.exe) and the folders server.bat searches. }
  SetArrayLength(Bases, 3);
  Bases[0] := ExpandConstant('{localappdata}\Programs\Python\Python315');
  Bases[1] := ExpandConstant('{localappdata}\Programs\Python\Python314');
  Bases[2] := ExpandConstant('{localappdata}\Programs\Python\Python313');
  for i := 0 to GetArrayLength(Bases) - 1 do
  begin
    ExePath := AddBackslash(Bases[i]) + 'python.exe';
    if PythonIsUsable(ExePath, '') then
    begin
      Log('Found Python in a per-user folder: ' + ExePath);
      Result := True;
      Exit;
    end;
  end;
end;

function InitializeSetup(): Boolean;
begin
  { One Python snippet used for every candidate: 64-bit, and version 3.14
    because the bundled wheels are cp314 (a 3.12 or 3.15 venv cannot install
    them). Doubled single quotes are Pascal escaping, so Python receives
    struct.calcsize('P'). The app itself supports 3.10+, but this check only
    decides whether the installer can skip the bundled 3.14.10 installer. }
  PyCheckCode := 'import struct,sys;sys.exit(0 if sys.version_info[:2] == (3,14) and struct.calcsize(''P'')==8 else 1)';
  NeedBundledPython := not FindSystemPython();
  if NeedBundledPython then
    Log('No usable Python 3.14 (64-bit) found: the bundled CPython 3.14.10 installer will run.')
  else
    Log('A usable Python 3.14 was found: the bundled installer will be skipped.');
  Result := True;
end;

function UseBundledPython(): Boolean;
begin
  Result := NeedBundledPython;
end;

// Program Files guard (3.4.1): refuse any install folder under a Program
// Files root. The app must write inventory.db, port.txt and backups inside
// its own folder, and Program Files is read-only for a standard user, so
// the app could not run or update there. The default folder is
// %LOCALAPPDATA%\InventoryProject; a user who browses to a Program Files
// folder is stopped here, on the directory page, and can pick another one.
// IsInProgramFiles compares against each root with a trailing backslash,
// so "C:\Program Files" and "C:\Program Files\Anything" match but
// "C:\Program Files2" does not. {pf} is the 64-bit Program Files dir on
// 64-bit Windows in 64-bit install mode, but {pf64} is the unambiguous
// 64-bit root, so both are checked; {commonpf64} is checked for symmetry
// with {commonpf}/{commonpf32}. Empty expansions are skipped, so a root
// that does not exist on this Windows cannot match everything.
function IsInProgramFiles(const Dir: String): Boolean;
var
  Roots: array of String;
  i: Integer;
  Root, DirNorm: String;
begin
  Result := False;
  DirNorm := AddBackslash(Dir);
  SetArrayLength(Roots, 6);
  Roots[0] := ExpandConstant('{pf}');
  Roots[1] := ExpandConstant('{pf32}');
  Roots[2] := ExpandConstant('{pf64}');
  Roots[3] := ExpandConstant('{commonpf}');
  Roots[4] := ExpandConstant('{commonpf32}');
  Roots[5] := ExpandConstant('{commonpf64}');
  for i := 0 to GetArrayLength(Roots) - 1 do
  begin
    if Roots[i] <> '' then
    begin
      Root := AddBackslash(Roots[i]);
      if (Root <> '\') and (Length(DirNorm) >= Length(Root)) and
         (CompareText(Copy(DirNorm, 1, Length(Root)), Root) = 0) then
      begin
        Result := True;
        Exit;
      end;
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    if IsInProgramFiles(WizardDirValue()) then
    begin
      MsgBox('Inventory Project cannot be installed in Program Files. ' +
        'The app must write its database, port file and backups inside ' +
        'its own folder, and Program Files is read-only for a standard ' +
        'user, so the app cannot run or update there. ' +
        'Please choose another folder, for example the default one.',
        mbError, MB_OK);
      Result := False;
    end;
  end;
end;

{ The installer must never claim success for a broken venv: setup_venv.bat
  can fail while Inno still sees exit code 0 (observed on Windows with an
  ensurepip failure). This checks the RESULT, not the exit code. }
function VenvIsHealthy(): Boolean;
var
  ResultCode: Integer;
  VenvPy: String;
begin
  Result := False;
  VenvPy := ExpandConstant('{app}\venv\Scripts\python.exe');
  if not FileExists(VenvPy) then
  begin
    Log('venv check: ' + VenvPy + ' does not exist');
    Exit;
  end;
  if Exec(VenvPy,
          '-c "import uvicorn, fastapi, sqlalchemy, openpyxl, zeroconf"',
          '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Result := (ResultCode = 0);
    Log('venv check: import exit code ' + IntToStr(ResultCode));
  end
  else
    Log('venv check: could not run ' + VenvPy);
end;

procedure SHChangeNotify(wEventId: Integer; uFlags: Cardinal; dwItem1: Cardinal; dwItem2: Cardinal);
  external 'SHChangeNotify@shell32.dll stdcall';

procedure RefreshShellIcons();
var
  ResultCode: Integer;
  Ie4u: String;
begin
  SHChangeNotify($08000000, 0, 0, 0);
  Ie4u := ExpandConstant('{sys}\ie4uinit.exe');
  if FileExists(Ie4u) then
  begin
    Exec(Ie4u, '-ClearIconCache', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exec(Ie4u, '-show', '', SW_HIDE, ewNoWait, ResultCode);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { [Run] entries run BEFORE ssPostInstall, so the venv check here happens
    after setup_venv.bat. Abort loudly instead of finishing with an app
    that cannot start. }
  if CurStep = ssPostInstall then
  begin
    RefreshShellIcons();
    if not VenvIsHealthy() then
    begin
      InstallError := True;
      RaiseException('The server environment could not be prepared.' + #13#10 +
        'The virtual environment in ' + ExpandConstant('{app}') +
        '\venv is incomplete or broken.' + #13#10 + #13#10 +
        'Run tools\build\setup_venv.bat by hand to see the full error, ' +
        'then run Setup again.');
    end;
    Log('venv verification passed.');
  end;
end;

[Run]
; 1) Bundled Python, ONLY when no usable Python 3.14 was found (Check above).
;    /quiet: no wizard. InstallAllUsers=0: per-user, no UAC, into
;    %LOCALAPPDATA%\Programs\Python\Python314. PrependPath=0: PATH is left
;    alone (the py launcher is enough). Include_launcher=1: `py -3`
;    works. Include_tcltk=1: the Tkinter Control Panel needs it.
;    Include_test=0: the stdlib test suite is dead weight here.
Filename: "{tmp}\python-3.14.10-amd64.exe"; Parameters: "/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=1 Include_tcltk=1 Include_test=0"; StatusMsg: "Installing Python 3.14.10 (bundled, no download)..."; Flags: waituntilterminated; Check: UseBundledPython
; 2) Virtualenv + dependencies, ALWAYS (idempotent: a healthy existing
;    venv is left alone, so upgrades are fast). Runs VISIBLE (no
;    runhidden) so the user sees venv creation and the offline pip
;    install progress; it takes a minute on a fresh machine.
Filename: "{app}\tools\build\setup_venv.bat"; Parameters: """{app}"""; StatusMsg: "Creating the virtual environment and installing dependencies (offline)..."; Flags: waituntilterminated
; 3) Offer the Control Panel after install. In 3.4.0 the venv already
;    exists by this point, so the panel works immediately (in 3.3.0 this
;    was unchecked because the first run still had to build the venv).
Filename: "{app}\tools\build\launch_control_panel.bat"; Description: "{cm:LaunchProgram,Inventory Project}"; Flags: nowait postinstall skipifsilent; Check: VenvIsHealthy

; [InstallDelete] only clears old wheels (see above); app files are never
; deleted, so a failed install can still be repaired over the old tree.
; [UninstallDelete] (3.6.2) removes only what is NOT user data: the
; venv created at install time (setup_venv.bat rebuilds it on the
; next install) and the __pycache__ bytecode folders. The server is
; stopped first (CurUninstallStepChanged above), so venv's
; python.exe is no longer locked. User data BY DESIGN stays: no
; entries for inventory.db (+ -wal/-shm), media\, archives\, _updates\,
; _update_backups\ or any backups -- deleting them would destroy
; the user's warehouse data.

[UninstallDelete]
Type: filesandordirs; Name: "{app}\venv"
Type: filesandordirs; Name: "{app}\app\__pycache__"
Type: filesandordirs; Name: "{app}\tools\control_panel\__pycache__"
#if ShipDatabase == "1"
; Development builds only: the shipped snapshot inventory.db is an
; installed (tracked) file, so Inno already removes it on uninstall.
; Its runtime -wal/-shm sidecars are untracked and would orphan in
; app\ if left, keeping the install folder alive. In RELEASE builds
; inventory.db is user data and stays, sidecars included.
Type: files; Name: "{app}\app\inventory.db-wal"
Type: files; Name: "{app}\app\inventory.db-shm"
#endif
