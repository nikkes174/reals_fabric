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
    if ($launcher) {
        $probe = Invoke-Native $launcher.Source @("-3.12", "-c", "import sys; print(sys.version.split()[0]); print(sys.executable)")
        if ($probe.ExitCode -eq 0 -and $probe.Output.Count -ge 2 -and [version]$probe.Output[0] -ge [version]"3.12" -and [version]$probe.Output[0] -lt [version]"3.13") {
            return @{ Path = $launcher.Source; Selector = "-3.12"; Executable = $probe.Output[-1] }
        }
    }

    # Some deployments have Python installed but not registered with py.exe. Use a versioned install path only
    # as a fallback after all requested py.exe selectors have been tried.
    $roots = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python"),
        (Join-Path $env:ProgramFiles "Python"),
        (Join-Path $env:ProgramFiles "Python Software Foundation")
    ) | Where-Object { $_ }
    foreach ($root in $roots) {
        foreach ($name in @("Python312", "Python 3.12")) {
            $candidate = Join-Path (Join-Path $root $name) "python.exe"
            if (Test-Path -LiteralPath $candidate) {
                $probe = Invoke-Native $candidate @("-c", "import sys; print(sys.version.split()[0])")
                if ($probe.ExitCode -eq 0 -and $probe.Output.Count -gt 0 -and [version]$probe.Output[0] -ge [version]"3.12" -and [version]$probe.Output[0] -lt [version]"3.13") {
                    Write-Warning "py.exe не обнаружил Python 3.12; использую найденную установку: $candidate"
                    return @{ Path = $candidate; Selector = $null; Executable = $candidate }
                }
            }
        }
    }
    throw "Найден только Python 3.12 поддерживается Reels Fabric. Проверены py -3.12 и стандартные versioned install paths."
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
$chromeCandidates = @(
    (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
if ($chromeCandidates.Count -gt 0) {
    $env:HYPERFRAMES_BROWSER_PATH = $chromeCandidates[0]
    Write-Host "OK: HyperFrames будет использовать системный Google Chrome: $env:HYPERFRAMES_BROWSER_PATH"
}
$toolsDir = Join-Path $PSScriptRoot "runtime\tools"
$ffmpegDir = Join-Path $toolsDir "ffmpeg\bin"
$ffmpegExe = Join-Path $ffmpegDir "ffmpeg.exe"
$ffprobeExe = Join-Path $ffmpegDir "ffprobe.exe"
New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
if (-not ((Test-Path -LiteralPath $ffmpegExe) -and (Test-Path -LiteralPath $ffprobeExe))) {
    $archive = Join-Path $toolsDir "ffmpeg-release-essentials.zip"
    $extract = Join-Path $toolsDir "_ffmpeg-extract"
    Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $archive
    Expand-Archive -LiteralPath $archive -DestinationPath $extract -Force
    $bin = Get-ChildItem -LiteralPath $extract -Directory | ForEach-Object { Join-Path $_.FullName "bin" } |
        Where-Object { (Test-Path (Join-Path $_ "ffmpeg.exe")) -and (Test-Path (Join-Path $_ "ffprobe.exe")) } |
        Select-Object -First 1
    if (-not $bin) { throw "Загруженный архив FFmpeg не содержит ffmpeg.exe и ffprobe.exe" }
    New-Item -ItemType Directory -Force -Path $ffmpegDir | Out-Null
    Copy-Item -Path (Join-Path $bin "*") -Destination $ffmpegDir -Recurse -Force
    Remove-Item -LiteralPath $extract -Recurse -Force
    Remove-Item -LiteralPath $archive -Force
}
# This affects setup and its child processes only; it does not modify the machine/user PATH.
$env:PATH = $ffmpegDir + [IO.Path]::PathSeparator + $env:PATH
$env:FFMPEG_BINARY = $ffmpegExe
$env:FFPROBE_BINARY = $ffprobeExe
Check-Version $ffmpegExe @("-version") ([version]"5.1.0") "FFmpeg"
Check-Version $ffprobeExe @("-version") ([version]"5.1.0") "FFprobe"
Check-Version $nodeCmd @("--version") ([version]"18.0.0") "Node.js"
Check-Version $npmCmd @("--version") ([version]"9.0.0") "npm"

# HyperFrames is optional for the existing Reels/Remotion workflow. Install its
# pinned local CLI only when the current Node runtime meets the upstream floor.
$hyperframesManifestPath = Join-Path $PSScriptRoot "config\hyperframes.dependencies.json"
$hyperframesManifest = Get-Content -LiteralPath $hyperframesManifestPath -Raw | ConvertFrom-Json
$hyperframesDir = Join-Path $PSScriptRoot "runtime\hyperframes"
$hyperframesPackage = Join-Path $hyperframesDir "package.json"
$hyperframesNodeVersion = [version]((Invoke-Native $nodeCmd @("--version")).Output[0].TrimStart("v"))
$hyperframesMinimumNode = [version]$hyperframesManifest.minimum_node
if ($hyperframesNodeVersion -lt $hyperframesMinimumNode) {
    Write-Warning "HyperFrames пропущен: требуется Node.js $hyperframesMinimumNode+, установлен $hyperframesNodeVersion. Установите актуальный Node.js LTS с https://nodejs.org/, откройте новый PowerShell и повторно запустите setup.ps1. Reels Fabric/Remotion продолжит устанавливаться как раньше."
} else {
    try {
        New-Item -ItemType Directory -Force -Path $hyperframesDir | Out-Null
        if (Test-Path -LiteralPath $hyperframesPackage) {
            $existingHyperframesPackage = Get-Content -LiteralPath $hyperframesPackage -Raw | ConvertFrom-Json
            if ($existingHyperframesPackage.name -ne "reals-fabric-hyperframes") {
                throw "Каталог $hyperframesDir уже содержит другой npm-проект; оставьте его нетронутым и установите HyperFrames отдельно."
            }
            if ($existingHyperframesPackage.dependencies.hyperframes -ne $hyperframesManifest.version -or
                ($existingHyperframesPackage.dependencies.gsap -and $existingHyperframesPackage.dependencies.gsap -ne $hyperframesManifest.gsap_version)) {
                throw "Версии HyperFrames/GSAP в $hyperframesPackage отличаются от закреплённых; проверьте файл вручную."
            }
            if (-not $existingHyperframesPackage.dependencies.gsap) {
                $existingHyperframesPackage.dependencies | Add-Member -NotePropertyName gsap -NotePropertyValue ([string]$hyperframesManifest.gsap_version)
                $existingHyperframesPackage | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $hyperframesPackage -Encoding utf8
            }
        } else {
            $hyperframesPackageData = @{
                name = "reals-fabric-hyperframes"
                version = "1.0.0"
                private = $true
                dependencies = @{ hyperframes = [string]$hyperframesManifest.version; gsap = [string]$hyperframesManifest.gsap_version }
            } | ConvertTo-Json -Depth 8
            Set-Content -LiteralPath $hyperframesPackage -Value $hyperframesPackageData -Encoding utf8
        }
        $hyperframesInstalledPackage = Join-Path $hyperframesDir "node_modules\hyperframes\package.json"
        $gsapInstalledPackage = Join-Path $hyperframesDir "node_modules\gsap\package.json"
        $installHyperframes = $true
        if (Test-Path -LiteralPath $hyperframesInstalledPackage) {
            $installedHyperframes = Get-Content -LiteralPath $hyperframesInstalledPackage -Raw | ConvertFrom-Json
            $installedGsap = if (Test-Path -LiteralPath $gsapInstalledPackage) { Get-Content -LiteralPath $gsapInstalledPackage -Raw | ConvertFrom-Json } else { $null }
            if ($installedHyperframes.version -eq $hyperframesManifest.version -and
                $installedGsap.version -eq $hyperframesManifest.gsap_version) { $installHyperframes = $false }
        }
        if ($installHyperframes) {
            Push-Location $hyperframesDir
            try {
                $result = Invoke-Native $npmCmd @("install", "--no-audit", "--no-fund")
                Assert-NativeSuccess $result "Установка HyperFrames CLI $($hyperframesManifest.version)"
                $result.Output | ForEach-Object { Write-Host $_ }
            } finally { Pop-Location }
        } else {
            Write-Host "OK: HyperFrames CLI $($hyperframesManifest.version) уже установлен"
        }
        $env:HYPERFRAMES_NO_TELEMETRY = "1"
        $env:HYPERFRAMES_CACHE_DIR = Join-Path $hyperframesDir "cache"
        $env:HYPERFRAMES_CONFIG_DIR = Join-Path $hyperframesDir "config"
        $env:PUPPETEER_CACHE_DIR = Join-Path $env:HYPERFRAMES_CACHE_DIR "puppeteer"
        $env:HYPERFRAMES_FFMPEG_PATH = $ffmpegExe
        $env:HYPERFRAMES_FFPROBE_PATH = $ffprobeExe
        $gsapSource = Join-Path $hyperframesDir "node_modules\gsap\dist\gsap.min.js"
        $gsapPackage = Get-Content -LiteralPath $gsapInstalledPackage -Raw | ConvertFrom-Json
        $gsapReadme = Join-Path $hyperframesDir "node_modules\gsap\README.md"
        if (-not (Test-Path -LiteralPath $gsapSource) -or -not (Test-Path -LiteralPath $gsapReadme) -or
            $gsapPackage.version -ne $hyperframesManifest.gsap_version) { throw "Не найдены закреплённый GSAP и его original license/attribution notice после npm install." }
        $vendorTargets = @(
            "examples\hyperframes\motion-demo\assets\vendor",
            "examples\hyperframes\hybrid-demo\assets\vendor",
            "examples\hyperframes\catalog-demo\assets\vendor"
        )
        foreach ($relative in $vendorTargets) {
            $vendor = Join-Path $PSScriptRoot $relative
            New-Item -ItemType Directory -Force -Path $vendor | Out-Null
            Copy-Item -LiteralPath $gsapSource -Destination (Join-Path $vendor "gsap.min.js") -Force
            Copy-Item -LiteralPath $gsapReadme -Destination (Join-Path $vendor "GSAP-README-LICENSE.md") -Force
        }
        Write-Host "OK: GSAP $($hyperframesManifest.gsap_version) скопирован локально вместе с лицензией во все HyperFrames demos."
        $hfCli = Join-Path $hyperframesDir "node_modules\hyperframes\bin\hyperframes.mjs"
        if ($env:HYPERFRAMES_BROWSER_PATH) {
            Write-Host "OK: загрузка отдельного Chromium пропущена; при render используется системный Chrome."
        } else {
            $browserResult = Invoke-Native $nodeCmd @($hfCli, "browser", "ensure")
            if ($browserResult.ExitCode -eq 0) {
                $browserResult.Output | ForEach-Object { Write-Host $_ }
            } else {
                Write-Warning "Не удалось установить HyperFrames Chromium сейчас. Повторите после подключения сети: python fabric.py browser ensure. $($browserResult.Output -join ' ')"
            }
        }
        Write-Host "HyperFrames cache: $($env:PUPPETEER_CACHE_DIR)"
    } catch {
        Write-Warning "Настройка HyperFrames не завершена: $($_.Exception.Message). Текущий Remotion-пайплайн остаётся доступен."
    }
}

$requiredSkills = @("hyperframes", "hyperframes-cli", "hyperframes-registry", "media-use", "figma", "slideshow",
    "remotion-to-hyperframes", "reverse-any-video", "style-sampling")
$skillRoot = Join-Path $PSScriptRoot ".agents\skills"
$skillLockPath = Join-Path $PSScriptRoot ".agents\.skill-lock.json"
if (-not (Test-Path -LiteralPath $skillLockPath)) { throw "Нет .agents/.skill-lock.json; официальный набор HyperFrames Skills не закреплён." }
$skillLock = Get-Content -LiteralPath $skillLockPath -Raw | ConvertFrom-Json
$missingSkills = @()
foreach ($skillName in $requiredSkills) {
    $entry = $skillLock.skills.PSObject.Properties[$skillName]
    $skillFile = Join-Path (Join-Path $skillRoot $skillName) "SKILL.md"
    if (-not $entry -or $entry.Value.ref -ne "v$($hyperframesManifest.version)" -or -not (Test-Path -LiteralPath $skillFile)) {
        $missingSkills += $skillName
    }
}
if ($missingSkills.Count) {
    throw "Отсутствуют/не закреплены официальные Skills: $($missingSkills -join ', '). Переустановите из корня проекта: npx skills@1.5.13 add https://github.com/heygen-com/hyperframes#v0.10.43 --skill hyperframes --skill hyperframes-cli --skill hyperframes-registry --skill media-use --skill figma --skill slideshow --skill remotion-to-hyperframes --skill reverse-any-video --skill style-sampling --agent universal --copy --full-depth --yes"
}
if (-not (Test-Path -LiteralPath (Join-Path $skillRoot "reels-fabric-hyperframes\SKILL.md"))) {
    throw "Нет локального workflow .agents/skills/reels-fabric-hyperframes/SKILL.md"
}
Write-Host "OK: девять HyperFrames Agent Skills закреплены на $($hyperframesManifest.version)"

$selection = Get-PythonSelection
$pythonCommand = @($selection.Path)
if ($selection.Selector) { $pythonCommand += $selection.Selector }
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $existingVersion = Invoke-Native $venvPython @("-c", "import sys; print(sys.version.split()[0])")
    Assert-NativeSuccess $existingVersion "Проверка существующей .venv"
    if (-not $existingVersion.Output.Count) { throw "Не удалось определить версию Python в существующей .venv." }
    $oldVersion = [version]$existingVersion.Output[0]
    if ($oldVersion -lt [version]"3.12" -or $oldVersion -ge [version]"3.13") {
        throw "Существующая .venv использует Python $oldVersion, требуется 3.12.x. Пересоздайте .venv вручную; данные workspace не затрагиваются."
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
if ($pythonVersion -lt [version]"3.12" -or $pythonVersion -ge [version]"3.13") {
    throw "Локальная .venv использует Python $pythonVersion, требуется Python 3.12.x."
}
Write-Host "OK: локальная .venv использует Python $pythonVersion ($venvPython)"

$importsCheck = Invoke-Native $venvPython @("-c", "import faster_whisper, PIL, numpy, psutil, jsonschema")
$consistencyCheck = Invoke-Native $venvPython @("-m", "pip", "check")
if ($importsCheck.ExitCode -ne 0 -or $consistencyCheck.ExitCode -ne 0) {
    $result = Invoke-Native $venvPython @("-m", "pip", "install", "-r", "requirements.txt")
    Assert-NativeSuccess $result "Установка Python-зависимостей в .venv"
} else {
    Write-Host "OK: Python-зависимости уже установлены и согласованы"
}
$result = Invoke-Python @($venvPython) @("-c", "import faster_whisper, PIL, numpy, psutil, jsonschema; print('Импорты faster_whisper, PIL, numpy, psutil, jsonschema: OK')")
Assert-NativeSuccess $result "Проверка Python-зависимостей"
$result.Output | ForEach-Object { Write-Host $_ }
$modelCache = Join-Path $env:USERPROFILE ".cache\huggingface\hub\models--Systran--faster-whisper-small"
if (Test-Path -LiteralPath $modelCache) {
    Write-Host "OK: faster-whisper small уже есть в локальном кэше"
} else {
    $result = Invoke-Python @($venvPython) @("-c", "from faster_whisper import download_model; print(download_model('small'))")
    Assert-NativeSuccess $result "Загрузка модели faster-whisper small для CPU"
    $result.Output | ForEach-Object { Write-Host $_ }
}

foreach ($dir in @("workspace", "workspace/jobs", "workspace/brands", "workspace/assets", "runtime", "config")) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
if (-not (Test-Path -LiteralPath "config/reels-fabric.json")) {
    Copy-Item -LiteralPath "config/reels-fabric.example.json" -Destination "config/reels-fabric.json"
}
$fabricConfigPath = Join-Path $PSScriptRoot "config\reels-fabric.json"
$fabricConfig = Get-Content -LiteralPath $fabricConfigPath -Raw | ConvertFrom-Json
$fabricConfig.transcription.provider = "faster-whisper"
$fabricConfig.transcription.model = "small"
$fabricConfig.transcription.device = "cpu"
$fabricConfig.transcription.compute_type = "int8"
$fabricConfig | ConvertTo-Json -Depth 32 | Set-Content -LiteralPath $fabricConfigPath -Encoding utf8

$kit = Join-Path $PSScriptRoot "plugins\it-reelsmaker\skills\it-reelsmaker\scripts\kit.py"
$remotion = Join-Path $PSScriptRoot "runtime\remotion"
if (-not (Test-Path -LiteralPath (Join-Path $remotion "package.json"))) {
    $result = Invoke-Native $venvPython @($kit, "new", $remotion)
    Assert-NativeSuccess $result "Создание Remotion-проекта через kit.py new"
    $result.Output | ForEach-Object { Write-Host $_ }
}
$remotionCli = Join-Path $remotion "node_modules\.bin\remotion.cmd"
if (-not (Test-Path -LiteralPath $remotionCli)) {
    Push-Location $remotion
    try {
        $result = Invoke-Native $npmCmd @("ci", "--no-audit", "--no-fund")
        Assert-NativeSuccess $result "Установка закреплённых npm-зависимостей Remotion"
        $result.Output | ForEach-Object { Write-Host $_ }
    } finally { Pop-Location }
} else {
    Write-Host "OK: Remotion npm-пакеты уже установлены"
}
Push-Location $remotion
try {
    $result = Invoke-Native $npmCmd @("run", "typecheck")
    Assert-NativeSuccess $result "Проверка совместимости и типов Remotion/Node.js"
    $result.Output | ForEach-Object { Write-Host $_ }
} finally { Pop-Location }
Push-Location $remotion
try {
    $remotionCmd = $remotionCli
    $result = Invoke-Native $remotionCmd @("browser", "ensure", "--browser=chrome")
    if ($result.ExitCode -ne 0) {
        Write-Warning "Remotion browser ensure вернула код $($result.ExitCode): $($result.Output -join [Environment]::NewLine)"
    } else {
        $result.Output | ForEach-Object { Write-Host $_ }
    }
} finally { Pop-Location }

Write-Host "Установка готова. Проверьте среду: .\.venv\Scripts\python.exe fabric.py doctor"
