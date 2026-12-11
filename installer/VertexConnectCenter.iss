#ifndef AppVersion
  #define AppVersion "0.3.13"
#endif
[Setup]
AppId={{8D64E91B-4C2A-4D7E-A285-91B3F72C0E41}
AppName=VertexConnect Center
AppVersion={#AppVersion}
AppPublisher=VertexLab
DefaultDirName={autopf}\VertexConnect Center
DefaultGroupName=VertexConnect Center
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=VertexConnect-Center-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=yes
WizardImageFile=
UninstallDisplayIcon={app}\VertexConnectCenter.exe
SetupIconFile=..\public\vertexlab.ico
CloseApplications=yes
[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
[Files]
Source: "assets\welcome.bmp"; Flags: dontcopy
Source: "assets\finished.bmp"; Flags: dontcopy
Source: "..\dist\VertexConnectCenter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Dirs]
Name: "{app}\Sessions"; Permissions: users-modify; Check: IsAdminInstallMode
Name: "{app}\Sessions"; Check: not IsAdminInstallMode
[Icons]
Name: "{group}\VertexConnect Center"; Filename: "{app}\VertexConnectCenter.exe"

[Messages]
ClickNext=
ClickFinish=
SelectDirBrowseLabel=Pulsa Instalar para continuar, o Examinar para elegir otra carpeta.
WelcomeLabel1=Bienvenido al instalador de VertexConnect Center
WelcomeLabel2=Instala el cliente de captura y sincronización automática para simuladores comerciales de iRacing.%n%nVertexConnect Center conecta el simulador y OBS de esta PC con el Hub de tu centro para subir telemetría, resultados y video automáticamente.%n%nPulsa Siguiente para elegir dónde instalarlo.
FinishedHeadingLabel=Simulador listo para vincular.
ConfirmUninstall=¿Desinstalar VertexConnect Center? Se eliminarán la aplicación, sus ajustes y la caché. Las sesiones y videos locales se conservarán.
FinishedLabel=VertexConnect Center ya está instalado.%n%nAl abrirlo, haz clic en "CENTRO" arriba a la derecha para pegar la URL de tu Hub y el token del simulador.

[UninstallDelete]
Type: files; Name: "{autodesktop}\VertexConnect Center.lnk"

[Code]
var
  DesktopShortcut, AutoStartWindows, StartConnect: TNewCheckBox;

procedure AddArtPanel(Page: TNewNotebookPage; Artwork: String);
var
  Panel: TPanel;
  Backdrop: TBitmapImage;
begin
  Panel := TPanel.Create(WizardForm);
  Panel.Parent := Page;
  Panel.SetBounds(0, 0, Page.ClientWidth div 2, Page.ClientHeight);
  Panel.BevelOuter := bvNone;
  Panel.Color := $100C0C;
  Backdrop := TBitmapImage.Create(WizardForm);
  Backdrop.Parent := Panel;
  Backdrop.SetBounds(0, 0, Panel.Width, Panel.Height);
  Backdrop.Bitmap.LoadFromFile(ExpandConstant('{tmp}\') + Artwork);
  Backdrop.Stretch := True;
end;

procedure InitializeWizard;
var
  TextLeft, TextWidth: Integer;
begin
  WizardForm.WizardBitmapImage.Visible := False;
  WizardForm.WizardBitmapImage2.Visible := False;
  ExtractTemporaryFile('welcome.bmp');
  ExtractTemporaryFile('finished.bmp');
  AddArtPanel(WizardForm.WelcomePage, 'welcome.bmp');
  AddArtPanel(WizardForm.FinishedPage, 'finished.bmp');
  TextLeft := (WizardForm.WelcomePage.ClientWidth div 2) + ScaleX(22);
  TextWidth := WizardForm.WelcomePage.ClientWidth - TextLeft - ScaleX(22);
  WizardForm.WelcomeLabel1.SetBounds(TextLeft, ScaleY(28), TextWidth, ScaleY(112));
  WizardForm.WelcomeLabel1.Font.Size := 17;
  WizardForm.WelcomeLabel2.SetBounds(TextLeft, ScaleY(151), TextWidth, WizardForm.WelcomePage.ClientHeight - ScaleY(165));
  WizardForm.FinishedHeadingLabel.SetBounds(TextLeft, ScaleY(28), TextWidth, ScaleY(78));
  WizardForm.FinishedHeadingLabel.Font.Size := 18;
  WizardForm.FinishedLabel.SetBounds(TextLeft, ScaleY(116), TextWidth, ScaleY(106));
  DesktopShortcut := TNewCheckBox.Create(WizardForm);
  DesktopShortcut.Parent := WizardForm.FinishedPage;
  DesktopShortcut.SetBounds(TextLeft, ScaleY(224), TextWidth, ScaleY(28));
  DesktopShortcut.Caption := 'Crear acceso directo en el escritorio';
  DesktopShortcut.Checked := True;
  AutoStartWindows := TNewCheckBox.Create(WizardForm);
  AutoStartWindows.Parent := WizardForm.FinishedPage;
  AutoStartWindows.SetBounds(TextLeft, ScaleY(256), TextWidth, ScaleY(28));
  AutoStartWindows.Caption := 'Iniciar automáticamente al encender Windows';
  AutoStartWindows.Checked := True;
  StartConnect := TNewCheckBox.Create(WizardForm);
  StartConnect.Parent := WizardForm.FinishedPage;
  StartConnect.SetBounds(TextLeft, ScaleY(288), TextWidth, ScaleY(28));
  StartConnect.Caption := 'Iniciar VertexConnect Center';
  StartConnect.Checked := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Launched: Boolean;
begin
  if (CurStep = ssDone) and DesktopShortcut.Checked then
    CreateShellLink(ExpandConstant('{autodesktop}\VertexConnect Center.lnk'),
      'VertexConnect Center', ExpandConstant('{app}\VertexConnectCenter.exe'),
      '', ExpandConstant('{app}'), ExpandConstant('{app}\VertexConnectCenter.exe'), 0, SW_SHOWNORMAL);
  if CurStep = ssDone then begin
    if AutoStartWindows.Checked then
      RegWriteStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run',
        'VertexConnectCenter', '"' + ExpandConstant('{app}\VertexConnectCenter.exe') + '" --minimized')
    else
      RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'VertexConnectCenter');
  end;
  if (CurStep = ssDone) and not WizardSilent and StartConnect.Checked then begin
    if IsAdminInstallMode then
      Launched := ExecAsOriginalUser(ExpandConstant('{app}\VertexConnectCenter.exe'), '', ExpandConstant('{app}'), SW_SHOWNORMAL, ewNoWait, ResultCode)
    else
      Launched := Exec(ExpandConstant('{app}\VertexConnectCenter.exe'), '', ExpandConstant('{app}'), SW_SHOWNORMAL, ewNoWait, ResultCode);
    if not Launched then
      MsgBox('La instalación terminó. Abre VertexConnect Center desde el menú Inicio.', mbInformation, MB_OK);
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpSelectDir then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
end;

function IsVertexConnectCenterRunning: Boolean;
var
  Locator, Services, Processes: Variant;
begin
  Result := False;
  Locator := CreateOleObject('WbemScripting.SWbemLocator');
  Services := Locator.ConnectServer('', 'root\CIMV2');
  Processes := Services.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name = ''VertexConnectCenter.exe''');
  Result := Processes.Count > 0;
end;

function InitializeSetup: Boolean;
begin
  Result := True;
  if WizardSilent then
    Exit;
  try
    if IsVertexConnectCenterRunning then begin
      MsgBox('Cierra VertexConnect Center desde el icono junto al reloj antes de instalar o actualizar.', mbInformation, MB_OK);
      Result := False;
    end;
  except
    Result := True;
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := False;
  try
    if IsVertexConnectCenterRunning then begin
      MsgBox('Cierra VertexConnect Center desde el icono junto al reloj antes de desinstalar.', mbInformation, MB_OK);
      Exit;
    end;
    Result := True;
  except
    MsgBox('No se pudo comprobar si VertexConnect Center sigue activo. Cierra la aplicación y vuelve a intentarlo.', mbError, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then begin
    if not Exec(ExpandConstant('{app}\VertexConnectCenter.exe'), '--uninstall-cleanup', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      Log('No se pudo limpiar la configuración; las sesiones se conservan.')
    else if ResultCode <> 0 then
      Log('Limpieza de configuración incompleta.');
  end;
end;
