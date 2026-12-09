$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Invoke-Native([string]$FilePath, [string[]]$CommandArgs) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $FilePath @CommandArgs 2>&1)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    $lines = @($output | ForEach-Object { $_.ToString() })
    return @{ ExitCode = $exitCode; Output = $lines }
}

function Require-Command([string]$Name) {
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "Не найдена зависимость: $Name" }
    return $cmd.Source
}

function Check-Version([string]$Path, [string[]]$CommandArgs, [version]$Minimum, [string]$Label) {
    $result = Invoke-Native $Path $CommandArgs
    $line = ($result.Output | Select-Object -First 1)
    if ($result.ExitCode -ne 0) { throw "Не удалось проверить версию $Label (код $($result.ExitCode)). Вывод: $($result.Output -join [Environment]::NewLine)" }
    $match = [regex]::Match($line, '\d+\.\d+(?:\.\d+)?')
    if (-not $match.Success) { throw "Не удалось разобрать версию $Label из: $line" }
    $versionText = $match.Value
    if (($versionText.Split('.')).Count -eq 2) { $versionText += '.0' }
    $version = [version]$versionText
    if ($version -lt $Minimum) { throw "$Label $Minimum или новее необходим. Найдено: $version" }
    Write-Host "OK: $Label $version"
}

function Get-PythonSelection {
    $launcher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if (-not $launcher) { throw "Не найден py.exe. Установите Python Launcher for Windows; глобальный PATH менять не нужно." }
    foreach ($minor in @("3.12", "3.11", "3.10")) {
        $probe = Invoke-Native $launcher.Source @("-" + $minor, "-c", "import sys; print(sys.version.split()[0]); print(sys.executable)")
        if ($probe.ExitCode -eq 0 -and $probe.Output.Count -ge 2) {
            return @{ Path = $launcher.Source; Selector = "-" + $minor; Executable = $probe.Output[-1] }
        }
    }

    # Some deployments have Python installed but not registered with py.exe. Use a versioned install path only
    # as a fallback after all requested py.exe selectors have been tried.
    $roots = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python"),
        (Join-Path $env:ProgramFiles "Python"),
        (Join-Path $env:ProgramFiles "Python Software Foundation")
    ) | Where-Object { $_ }
    foreach ($minor in @("3.12", "3.11", "3.10")) {
        $names = @("Python$($minor.Replace('.', ''))", "Python $minor")
        foreach ($root in $roots) {
            foreach ($name in $names) {
                $candidate = Join-Path (Join-Path $root $name) "python.exe"
                if (Test-Path -LiteralPath $candidate) {
                    $probe = Invoke-Native $candidate @("-c", "import sys; print(sys.version.split()[0])")
                    if ($probe.ExitCode -eq 0 -and $probe.Output.Count -gt 0 -and [version]$probe.Output[0] -ge [version]"3.10") {
                        Write-Warning "py.exe не обнаружил зарегистрированные установки; использую найденный Python ${minor}: $candidate"
                        return @{ Path = $candidate; Selector = $null; Executable = $candidate }
                    }
                }
            }
        }
    }
    throw "Не найдена поддерживаемая установка Python. Проверены py -3.12, py -3.11, py -3.10 и стандартные versioned install paths."
}

function Invoke-Python([string[]]$PythonCommand, [string[]]$CommandArgs) {
    $file = $PythonCommand[0]
    $argsToRun = @()
    if ($PythonCommand.Count -gt 1) { $argsToRun += $PythonCommand[1..($PythonCommand.Count - 1)] }
    $argsToRun += $CommandArgs
    return Invoke-Native $file $argsToRun
}

function Assert-NativeSuccess($Result, [string]$Label) {
    if ($Result.ExitCode -ne 0) {
        throw "$Label завершилась с кодом $($Result.ExitCode). Вывод: $($Result.Output -join [Environment]::NewLine)"
    }
}

$nodeCmd = Require-Command "node.exe"
$npmCmd = Require-Command "npm.cmd"
$ffmpegCmd = Get-Command "ffmpeg.exe" -ErrorAction SilentlyContinue
$ffprobeCmd = Get-Command "ffprobe.exe" -ErrorAction SilentlyContinue
Check-Version $nodeCmd @("--version") ([version]"18.0.0") "Node.js"
Check-Version $npmCmd @("--version") ([version]"9.0.0") "npm"

$selection = Get-PythonSelection
$pythonCommand = @($selection.Path)
if ($selection.Selector) { $pythonCommand += $selection.Selector }
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $existingVersion = Invoke-Native $venvPython @("-c", "import sys; print(sys.version.split()[0])")
    Assert-NativeSuccess $existingVersion "Проверка существующей .venv"
    if (-not $existingVersion.Output.Count) { throw "Не удалось определить версию Python в существующей .venv." }
    $oldVersion = [version]$existingVersion.Output[0]
    if ($oldVersion -lt [version]"3.10") {
        throw "Существующая .venv использует Python $oldVersion. Пересоздайте её вручную: удалите .venv и повторно запустите setup.ps1. Данные workspace не затрагиваются."
    }
} else {
    if ($selection.Selector) {
        $createVenv = Invoke-Native $selection.Path @($selection.Selector, "-m", "venv", ".venv")
    } else {
        $createVenv = Invoke-Native $selection.Executable @("-m", "venv", ".venv")
    }
    Assert-NativeSuccess $createVenv "Создание виртуального окружения"
    if (-not (Test-Path -LiteralPath $venvPython)) { throw "Python не создал ожидаемый файл $venvPython" }
}

# Use the requested version query against the selected local interpreter, never PATH's global Python.
$localVersion = Invoke-Native $venvPython @("-c", "import sys; print(sys.version.split()[0])")
Assert-NativeSuccess $localVersion "Проверка локального Python"
if (-not $localVersion.Output.Count) { throw "Локальный Python не вернул номер версии." }
$pythonVersion = [version]$localVersion.Output[0]
if ($pythonVersion -lt [version]"3.10") {
    throw "Локальная .venv использует Python $pythonVersion. Пересоздайте её вручную с Python 3.10 или новее."
}
Write-Host "OK: локальная .venv использует Python $pythonVersion ($venvPython)"

$result = Invoke-Native $venvPython @("-m", "pip", "install", "--upgrade", "pip")
Assert-NativeSuccess $result "Обновление pip в .venv"
$result = Invoke-Native $venvPython @("-m", "pip", "install", "-r", "requirements-windows.txt")
Assert-NativeSuccess $result "Установка Python-зависимостей в .venv"

foreach ($dir in @("workspace", "workspace/jobs", "workspace/brands", "workspace/assets", "runtime", "config")) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
if (-not (Test-Path -LiteralPath "config/reels-fabric.json")) {
    Copy-Item -LiteralPath "config/reels-fabric.example.json" -Destination "config/reels-fabric.json"
}

$kit = Join-Path $PSScriptRoot "plugins\it-reelsmaker\skills\it-reelsmaker\scripts\kit.py"
$remotion = Join-Path $PSScriptRoot "runtime\remotion"
if (-not (Test-Path -LiteralPath (Join-Path $remotion "package.json"))) {
    $result = Invoke-Native $venvPython @($kit, "new", $remotion)
    Assert-NativeSuccess $result "Создание Remotion-проекта через kit.py new"
    $result.Output | ForEach-Object { Write-Host $_ }
}
if (-not (Test-Path -LiteralPath (Join-Path $remotion "node_modules"))) {
    Push-Location $remotion
    try {
        $result = Invoke-Native $npmCmd @("install")
        Assert-NativeSuccess $result "Установка локальных npm-зависимостей Remotion"
        $result.Output | ForEach-Object { Write-Host $_ }
    } finally { Pop-Location }
}
Push-Location $remotion
try {
    $remotionCmd = Join-Path $remotion "node_modules\.bin\remotion.cmd"
    $result = Invoke-Native $remotionCmd @("browser", "ensure", "--browser=chrome")
    if ($result.ExitCode -ne 0) {
        Write-Warning "Remotion browser ensure вернула код $($result.ExitCode): $($result.Output -join [Environment]::NewLine)"
    } else {
        $result.Output | ForEach-Object { Write-Host $_ }
    }
} finally { Pop-Location }

Write-Host "Установка готова. Проверьте среду: .\.venv\Scripts\python.exe fabric.py doctor"