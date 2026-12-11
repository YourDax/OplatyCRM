param(
    [string]$Python = "python",
    [string]$OutputDirectory = "dist"
)

$ErrorActionPreference = "Stop"
$previousPythonPath = $env:PYTHONPATH
Push-Location $PSScriptRoot
try {
    $env:PYTHONPATH = Join-Path $PSScriptRoot ".build\crm-packages"
    $requirementsHash = (Get-FileHash requirements.txt).Hash
    $dependencyStamp = Join-Path $env:PYTHONPATH "requirements.sha256"
    if (-not (Test-Path (Join-Path $env:PYTHONPATH "PyInstaller\__main__.py")) -or
        -not (Test-Path (Join-Path $env:PYTHONPATH "playwright\driver\node.exe")) -or
        -not (Test-Path (Join-Path $env:PYTHONPATH "PySide6\QtWidgets.pyd")) -or
        -not (Test-Path $dependencyStamp) -or
        (Get-Content $dependencyStamp -Raw).Trim() -ne $requirementsHash) {
        & $Python -m pip install --upgrade --target $env:PYTHONPATH -r requirements.txt PyInstaller==6.19.0
        if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
        Set-Content -Path $dependencyStamp -Value $requirementsHash
    }

    $versionFile = Join-Path $PSScriptRoot "VERSION"
    $iconFile = Join-Path $PSScriptRoot "oplati.ico"
    $bananaGif = Join-Path $PSScriptRoot "assets\banana-loop.gif"
    $options = @("--noconfirm", "--clean", "--windowed", "--onefile", "--name", "Oplati-portable",
                 "--icon", $iconFile, "--add-data", "${iconFile}:.", "--add-data", "${bananaGif}:assets",
                 "--collect-data", "playwright", "--add-data", "${versionFile}:.", "--workpath", ".build\work-crm",
                 "--specpath", ".build", "--distpath", $OutputDirectory, "qt_preview.py")
    & $Python -S -m PyInstaller @options
    if ($LASTEXITCODE -ne 0) { throw "Windows build failed." }

    $bridgeOptions = @("--noconfirm", "--windowed", "--onefile", "--optimize", "2", "--name", "Oplati",
                       "--icon", $iconFile,
                       "--exclude-module", "multiprocessing", "--exclude-module", "decimal",
                       "--exclude-module", "bz2", "--exclude-module", "lzma", "--exclude-module", "xml",
                       "--add-data", "${versionFile}:.", "--workpath", ".build\work-bridge",
                       "--specpath", ".build", "--distpath", $OutputDirectory, "update_bridge.py")
    & $Python -S -m PyInstaller @bridgeOptions
    if ($LASTEXITCODE -ne 0) { throw "Update bridge build failed." }
    if ((Get-Item (Join-Path $OutputDirectory "Oplati.exe")).Length -gt 12000000) {
        throw "Update bridge exceeds 12 MB."
    }
}
finally {
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
