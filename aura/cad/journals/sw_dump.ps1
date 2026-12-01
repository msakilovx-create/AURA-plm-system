# Читает дерево сборки SolidWorks и список всех связанных файлов.
# AURA_SW_OUT — папка для dump.json
# AURA_SW_FILE — какой файл открыть. Если пусто, берётся уже открытая модель.
$ErrorActionPreference = 'Continue'
$outDir = $env:AURA_SW_OUT
$want = $env:AURA_SW_FILE
if (-not $outDir) { exit 2 }
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

function Write-Dump($obj) {
  $json = $obj | ConvertTo-Json -Depth 80 -Compress
  [IO.File]::WriteAllText((Join-Path $outDir 'dump.json'), $json, [Text.UTF8Encoding]::new($false))
}

function Write-QuestPhase($phase) {
  if ($env:AURA_SW_ACTION -in @('quest-glb', 'quest-step')) {
    [IO.File]::AppendAllText((Join-Path $outDir 'sw-progress.log'), $phase + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
  }
}

# Use vtable interfaces from the installed PIA. PowerShell late binding can
# fail with TYPE_E_ELEMENTNOTFOUND even while SolidWorks itself works.
try {
  Write-QuestPhase 'Подключаемся к SOLIDWORKS'
  $registered = @(Get-ChildItem 'Registry::HKEY_CLASSES_ROOT' | Where-Object { $_.PSChildName -match '^SldWorks\.Application\.\d+$' } | Sort-Object { [int]($_.PSChildName.Split('.')[-1]) } -Descending | ForEach-Object { $_.PSChildName })
  $ids = $registered + @('SldWorks.Application')
  $application = $null
  $selected = 'SldWorks.Application'
  foreach ($id in $ids) {
    try { $application = [Runtime.InteropServices.Marshal]::GetActiveObject($id); $selected = $id; break } catch {}
  }
  $clsid = (Get-ItemProperty ("Registry::HKEY_CLASSES_ROOT\$selected\CLSID") -ErrorAction Stop).'(default)'
  $server = (Get-ItemProperty ("Registry::HKEY_CLASSES_ROOT\CLSID\$clsid\LocalServer32") -ErrorAction Stop).'(default)'
  if ($server -match '^"([^"]+\.exe)"') { $exePath = $Matches[1] }
  elseif ($server -match '^(.*?\.exe)') { $exePath = $Matches[1] }
  else { throw 'Не найден путь SolidWorks в реестре.' }
  $interop = Join-Path ([IO.Path]::GetDirectoryName($exePath)) 'SolidWorks.Interop.sldworks.dll'
  if (-not (Test-Path -LiteralPath $interop)) {
    $interop = Join-Path ([IO.Path]::GetDirectoryName($exePath)) 'api\redist\SolidWorks.Interop.sldworks.dll'
  }
  Add-Type -Path $interop -ErrorAction Stop
  Add-Type -ReferencedAssemblies @($interop,'System.Drawing.dll') -Path (Join-Path $PSScriptRoot 'sw_typed.cs') -ErrorAction Stop
  if ($env:AURA_SW_ACTION -eq 'quest-watch') {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $sessionId = (Get-Process -Id $PID).SessionId
    while ($true) {
      $state = @{}
      try {
        if ($null -eq $application) {
          $process = Get-Process SLDWORKS -ErrorAction SilentlyContinue |
            Where-Object SessionId -eq $sessionId | Select-Object -First 1
          if ($process) {
            if ($process.Responding) {
              $application = [AuraSolidWorksReader]::FindSession($process.Id)
              if ($null -eq $application) { $application = New-Object -ComObject $selected -ErrorAction Stop }
            } else {
              Start-Sleep -Seconds 2
              continue
            }
          }
        }
        if ($null -ne $application) {
          $doc = [AuraSolidWorksReader]::QuestDocument($application)
          if ($null -ne $doc) { $state = $doc }
        }
      } catch {
        $application = $null
        Start-Sleep -Seconds 2
        continue
      }
      [Console]::WriteLine(($state | ConvertTo-Json -Compress))
      Start-Sleep -Seconds 2
    }
  }
  if ($null -eq $application -and $env:AURA_SW_ACTION -in @('quest-glb', 'quest-step', 'create-part')) {
    $sessionId = (Get-Process -Id $PID).SessionId
    $running = @(Get-Process SLDWORKS -ErrorAction SilentlyContinue | Where-Object SessionId -eq $sessionId)
    foreach ($process in $running) {
      $application = [AuraSolidWorksReader]::FindSession($process.Id)
      if ($null -ne $application) { break }
    }
    if ($null -eq $application) {
      if ($running | Where-Object { -not $_.Responding }) {
        throw 'Нет доступа к открытому SOLIDWORKS. Проверьте загрузку модели и запущены ли AURA и SOLIDWORKS с одинаковыми правами Windows.'
      }
      if (-not $want -and -not $running.Count -and $env:AURA_SW_ACTION -ne 'create-part') { throw 'Откройте сборку в SOLIDWORKS на этом ПК.' }
    }
  }
  if ($null -eq $application) { $application = New-Object -ComObject $selected }
  $result = if ($env:AURA_SW_ACTION -eq 'create-part') {
    $request = Get-Content -LiteralPath (Join-Path $outDir 'part.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $properties = @{}
    foreach ($property in $request.properties.PSObject.Properties) {
      $properties[$property.Name] = [string]$property.Value
    }
    [AuraSolidWorksReader]::CreatePart($application, [string]$request.path, $properties)
    @{ created = $true }
  } elseif ($env:AURA_SW_ACTION -eq 'capture') {
    [AuraSolidWorksReader]::Capture($application, $want, $env:AURA_SW_CONFIG, $outDir)
  } elseif ($env:AURA_SW_ACTION -eq 'mass') {
    [AuraSolidWorksReader]::CalculateMass($application, $want, $env:AURA_SW_CONFIG)
  } elseif ($env:AURA_SW_ACTION -in @('quest-glb', 'quest-step')) {
    [AuraSolidWorksReader]::ExportForQuest($application, $want, $env:AURA_SW_CONFIG, $env:AURA_SW_STEP, $env:AURA_SW_GLB, $outDir)
  } else {
    [AuraSolidWorksReader]::Read($application, $want)
  }
  [AuraSolidWorksReader]::WriteDump($result, (Join-Path $outDir 'dump.json'))
  exit 0
} catch {
  Write-Dump @{ error = ('Ошибка API SolidWorks: ' + $_.Exception.GetBaseException().Message) }
  exit 5
}
