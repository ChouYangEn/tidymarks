; Bookmark Tagger Windows installer (Inno Setup 6.7). Built by packaging\build.ps1, which stages:
;   {#StageDir}\python\   CPython 3.11 (python-build-standalone) with the app's dependencies already installed
;   {#StageDir}\app\      run.py, starter.pyw, VERSION, app\, data\schema.example.json, data\sample_bookmarks.html,
;                         packaging\bookmark-tagger.ico, packaging\installed-packages.txt
;   {#StageDir}\LICENSE.txt  (only when the repo has a LICENSE file; build.ps1 then passes /DLicenseFile=...)
; Per-user install without administrator rights ({localappdata}\Programs\BookmarkTagger by default).
; The user's data lives in %LOCALAPPDATA%\BookmarkTagger (data\ = bookmarks database, tag definitions,
; LLM settings; logs\; run\) - see starter.pyw. Uninstalling removes logs\ and run\ and asks before deleting data\.
; BOOKMARK_TAGGER_HOME (starter.pyw) is honoured here too.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #define StageDir "_build\stage"
#endif
#ifndef OutDir
  #define OutDir "dist"
#endif
#ifndef IslDir
  #define IslDir "_build\isl"
#endif
#ifndef IconFile
  #define IconFile "bookmark-tagger.ico"
#endif
#define RepoUrl "https://github.com/ChouYangEn/chrome_bookmark_cleaner"

[Setup]
AppId={{3FFC3263-A95A-4123-807C-370FFC643F3B}
AppName=Bookmark Tagger
AppVersion={#AppVersion}
AppVerName=Bookmark Tagger {#AppVersion}
AppPublisher=ChouYangEn
AppPublisherURL={#RepoUrl}
AppSupportURL={#RepoUrl}/issues
AppUpdatesURL={#RepoUrl}/releases
VersionInfoVersion={#AppVersion}
VersionInfoDescription=Bookmark Tagger 安裝程式
DefaultDirName={autopf}\BookmarkTagger
DefaultGroupName=Bookmark Tagger
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
#ifdef LicenseFile
LicenseFile={#LicenseFile}
#endif
OutputDir={#OutDir}
OutputBaseFilename=BookmarkTagger-Setup-{#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\app\packaging\bookmark-tagger.ico
UninstallDisplayName=Bookmark Tagger {#AppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
ShowLanguageDialog=no
; a running copy is stopped in PrepareToInstall / InitializeUninstall (starter.pyw --stop)
CloseApplications=no
RestartApplications=no

[Languages]
Name: "zhtw"; MessagesFile: "{#IslDir}\ChineseTraditional.isl"

[Messages]
; messages newer than the unofficial Traditional Chinese translation
zhtw.RetryCancelSelectAction=選擇要怎麼做
zhtw.RetryCancelRetry=重試(&T)
zhtw.RetryCancelCancel=取消
zhtw.FinishedLabel=Bookmark Tagger 已安裝完成。%n%n啟動後會出現一個小視窗（使用期間不要關），瀏覽器會自動打開。到「匯入」頁按「掃描本機瀏覽器」就能開始。

[CustomMessages]
zhtw.LaunchApp=啟動 Bookmark Tagger
zhtw.ShortcutComment=Bookmark Tagger：書籤整理器（本機 AI 分類、分群、寫回瀏覽器）
zhtw.AskDeleteData=要一併刪除你的書籤資料（資料庫、標籤定義、LLM 設定）嗎？%n%n%1%n%n建議選「否」保留，日後重新安裝可以直接使用。
zhtw.DataKept=你的資料仍保留在：%n%1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; an upgrade replaces the program files completely (the user's data is elsewhere)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef LicenseFile
Source: "{#StageDir}\LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
#endif

[Icons]
Name: "{autoprograms}\Bookmark Tagger"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I ""{app}\app\starter.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\bookmark-tagger.ico"; Comment: "{cm:ShortcutComment}"
Name: "{autodesktop}\Bookmark Tagger"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I ""{app}\app\starter.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\bookmark-tagger.ico"; Comment: "{cm:ShortcutComment}"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I ""{app}\app\starter.pyw"""; WorkingDir: "{app}\app"; \
  Description: "{cm:LaunchApp}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; files Python writes at run time (__pycache__ ...)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: dirifempty; Name: "{app}"

[Code]
function HomeDir(): String;
begin
  Result := GetEnv('BOOKMARK_TAGGER_HOME');
  if Trim(Result) = '' then
    Result := ExpandConstant('{localappdata}') + '\BookmarkTagger';
end;

{ Ask a running copy (starter.pyw writes its port and a stop token into HomeDir\run) to quit. }
procedure StopApp(AppDir: String);
var
  Py, Launcher: String;
  Code: Integer;
begin
  Py := AppDir + '\python\python.exe';
  Launcher := AppDir + '\app\starter.pyw';
  if FileExists(Py) and FileExists(Launcher) and FileExists(HomeDir() + '\run\starter.json') then begin
    if not Exec(Py, '-I "' + Launcher + '" --stop', AppDir + '\app', SW_HIDE, ewWaitUntilTerminated, Code) then
      Log('launcher --stop could not start');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  StopApp(ExpandConstant('{app}'));
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  StopApp(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  H, D: String;
begin
  if CurUninstallStep = usPostUninstall then begin
    H := HomeDir();
    { only folders starter.pyw itself creates - never the whole home folder blindly }
    DelTree(H + '\logs', True, True, True);
    DelTree(H + '\run', True, True, True);
    D := H + '\data';
    if DirExists(D) and not UninstallSilent() then begin
      if SuppressibleMsgBox(FmtMessage(CustomMessage('AskDeleteData'), [D]), mbConfirmation,
                            MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(D, True, True, True)
      else
        MsgBox(FmtMessage(CustomMessage('DataKept'), [D]), mbInformation, MB_OK);
    end;
    RemoveDir(H);
  end;
end;
