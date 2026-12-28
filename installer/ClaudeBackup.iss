; Установщик «Бэкап Claude» для Windows: мастер вместо командной строки.
; Сам ничего не ставит — запускает scripts\install.ps1 без окна консоли и показывает ход.
; Программа скачивается свежей из ветки main, поэтому повторный запуск того же файла обновляет её.
; Сборка: ISCC.exe /DAppVersion=0.9.1 installer\ClaudeBackup.iss  (файл — UTF-8 с BOM)

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6B0E3C1E-6B0B-4B5F-9C55-2C1B8E0B7A41}
AppName=Бэкап Claude
AppVersion={#AppVersion}
AppVerName=Бэкап Claude
AppPublisher=BUTLER
AppPublisherURL=https://github.com/BUTLER-SPB/ClaudeDataBackup
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
; 64-битный режим: иначе {sys} ведёт к 32-битному PowerShell
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DefaultDirName={localappdata}\Programs\ClaudeBackup
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
WizardStyle=modern dynamic
SetupIconFile=..\assets\app-icon.ico
UninstallDisplayIcon={app}\app-icon.ico
UninstallDisplayName=Бэкап Claude
OutputDir=..\dist
OutputBaseFilename=ClaudeBackup-Setup
SetupLogging=yes
CloseApplications=no
; Защита Setup от чужих ссылок на папки передаётся и дочерним программам, а uv без прав
; администратора связывает версии Python именно ими. Прав у установщика нет — защищать нечего
RedirectionGuard=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Messages]
ru.WelcomeLabel1=Бэкап Claude
ru.WelcomeLabel2=Программа сохраняет чаты claude.ai и сессии Claude Code, а потом помогает их восстановить.%n%nНужен интернет. Установка занимает 1–3 минуты, права администратора не нужны.%n%nЕсли программа уже стоит, она обновится: бэкапы и настройки сохранятся. Открытая программа закроется, поэтому дождитесь конца бэкапа, если он идёт.
ru.ClickNext=Нажмите «Установить», чтобы начать, или «Отмена», чтобы выйти.
ru.FinishedHeadingLabel=Готово
ru.FinishedLabel=«Бэкап Claude» установлен. Ярлык Claude Backup — на рабочем столе и в меню «Пуск».
ru.FinishedLabelNoIcons=«Бэкап Claude» установлен. Ярлык Claude Backup — на рабочем столе и в меню «Пуск».
ru.ConfirmUninstall=Удалить «Бэкап Claude»?%n%nБэкапы и настройки останутся на компьютере.

[Files]
Source: "..\scripts\install.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\assets\app-icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Run]
Filename: "{localappdata}\ClaudeDataBackup\venv\Scripts\claude-backup.exe"; WorkingDir: "{%USERPROFILE}"; Description: "Открыть «Бэкап Claude»"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install.ps1"" -Uninstall"; Flags: runhidden; RunOnceId: "RemoveApp"

[Code]
var
  Page: TOutputMarqueeProgressWizardPage;
  Reason: String;

procedure InitializeWizard;
begin
  Page := CreateOutputMarqueeProgressPage('Установка', 'Это займёт 1–3 минуты. Окно закрывать не нужно.');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpWelcome then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
end;

procedure OnLine(const S: String; const Error, FirstLine: Boolean);
begin
  Log(S);
  if Pos('Installing uv', S) > 0 then
    Page.SetText('Готовлю компоненты…', '')
  else if (Pos('Downloading BUTLER', S) > 0) or (Pos('Copying source', S) > 0) then
    Page.SetText('Скачиваю программу…', '')
  else if Pos('Getting Python', S) > 0 then
    Page.SetText('Скачиваю Python только для этой программы…', '')
  else if Pos('Installing the app', S) > 0 then
    Page.SetText('Устанавливаю программу и всё, что ей нужно…', '')
  else if Pos('Installing WebView2', S) > 0 then
    Page.SetText('Ставлю компонент Microsoft WebView2…', '')
  else if Pos('trying again', S) > 0 then
    Page.SetText('Связь прервалась, пробую ещё раз…', '');
  if (Pos('error:', S) = 1) or ((Pos(' failed: ', S) > 0) and (Pos('+', S) = 0)) then
    Reason := S;
  Page.Animate;
end;

{ Работа идёт здесь: если вернуть текст ошибки, мастер покажет его и ничего не зарегистрирует }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
  Ok: Boolean;
begin
  Result := '';
  Code := -1;
  Reason := '';
  ExtractTemporaryFile('install.ps1');
  Page.SetText('Начинаю…', '');
  Page.Show;
  try
    try
      Ok := ExecAndLogOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
        '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\install.ps1') + '" -NoLaunch',
        ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Code, @OnLine);
    except
      Ok := False;
      Log(GetExceptionMessage);
    end;
  finally
    Page.Hide;
  end;
  if (not Ok) or (Code <> 0) then
  begin
    Result := 'Установить не получилось. Прежняя версия, если она была, не тронута.' + #13#10 +
      'Проверьте интернет и запустите установщик ещё раз.' + #13#10#13#10;
    if Reason <> '' then
      Result := Result + 'Причина: ' + Reason + #13#10#13#10;
    Result := Result +
      'Если не поможет, пришлите тому, кто дал вам программу, этот файл:' + #13#10 + ExpandConstant('{log}');
  end;
end;
