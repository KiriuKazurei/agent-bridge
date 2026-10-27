param([string]$QtRoot = 'D:\Applications\Qt\6.8.3\msvc2022_64', [switch]$Deploy)
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$Build = Join-Path $Root '.run-data\desktop\build'
if (-not (Test-Path -LiteralPath (Join-Path $QtRoot 'lib\cmake\Qt6\Qt6Config.cmake'))) { throw "Qt SDK not found: $QtRoot" }
$VsWhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
$VsPath = & $VsWhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $VsPath) { throw 'MSVC C++ toolchain not found' }
& (Join-Path $VsPath 'Common7\Tools\Launch-VsDevShell.ps1') -Arch amd64 -HostArch amd64 -SkipAutomaticLocation | Out-Null
& cmake -S (Join-Path $Root 'desktop') -B $Build -G Ninja '-DCMAKE_BUILD_TYPE=Release' '-DCMAKE_TRY_COMPILE_CONFIGURATION=Release' "-DCMAKE_PREFIX_PATH=$QtRoot"
if ($LASTEXITCODE) { throw 'CMake configure failed' }
& cmake --build $Build --parallel 4
if ($LASTEXITCODE) { throw 'Desktop build failed' }
if ($Deploy) {
    $App = Join-Path $Root '.run-data\desktop\app'
    New-Item -ItemType Directory -Force -Path $App | Out-Null
    Copy-Item -LiteralPath (Join-Path $Build 'ConductorDesktop.exe') -Destination (Join-Path $App 'ConductorDesktop.exe')
    & (Join-Path $QtRoot 'bin\windeployqt.exe') --release --no-translations --no-opengl-sw --no-compiler-runtime --no-system-d3d-compiler --no-system-dxc-compiler --no-quick-import --skip-plugin-types generic,iconengines,imageformats,networkinformation,tls (Join-Path $App 'ConductorDesktop.exe')
    if ($LASTEXITCODE) { throw 'Qt deployment failed' }
    $Licenses = Join-Path $App 'licenses'
    New-Item -ItemType Directory -Force -Path $Licenses | Out-Null
    Copy-Item -LiteralPath (Join-Path $Root 'desktop\qt\icons\LICENSE') -Destination (Join-Path $Licenses 'ant-design-icons.txt')
    Copy-Item -LiteralPath (Join-Path $Root 'desktop\qt\icons\brands\LICENSE-lobehub') -Destination (Join-Path $Licenses 'lobehub-icons.txt')
    Copy-Item -LiteralPath (Join-Path $Root 'desktop\qt\icons\brands\LICENSE-dsh') -Destination (Join-Path $Licenses 'dsh-icon.txt')
}
if ($Deploy) { Write-Output (Join-Path $App 'ConductorDesktop.exe') } else { Write-Output (Join-Path $Build 'ConductorDesktop.exe') }
