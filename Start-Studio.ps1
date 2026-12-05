param([switch]$PrepareOnly)
$ErrorActionPreference = 'Stop'
# Setup can be launched from PowerShell 7. Load the Windows PowerShell modules
# shipped with the interpreter that actually runs this script.
$env:PSModulePath = "$PSHOME\Modules;" + $env:PSModulePath
$appDir = $PSScriptRoot
$runtime = Join-Path $appDir '.runtime'
$pythonDir = Join-Path $runtime 'python'
$python = Join-Path $pythonDir 'python.exe'
$version = '3.13.17'
$pythonHash = 'dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5'
$deps = Join-Path $appDir 'requirements.txt'
$desktopDeps = Join-Path $appDir 'requirements-ui.txt'
$installId = (Get-FileHash $deps).Hash + (Get-FileHash $desktopDeps).Hash + $pythonHash
$ready = Join-Path $runtime 'online-runtime.id'
$mutex = New-Object Threading.Mutex($false, 'Local\SingSingAIStudioArduinoRuntime')
$locked = $false
function Test-WebViewRuntime {
    $client = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($key in @("HKCU:\Software\$client", "HKLM:\Software\WOW6432Node\$client", "HKLM:\Software\$client")) {
        $installedVersion = Get-ItemPropertyValue -LiteralPath $key -Name pv -ErrorAction SilentlyContinue
        if ($installedVersion -and ([version]$installedVersion).Major -gt 0) { return $true }
    }
    return $false
}

function Install-MicrosoftRuntime([string]$name, [string]$url, [string[]]$options) {
    Write-Host "Preparing $name..."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $installer = Join-Path ([IO.Path]::GetTempPath()) ('Studio-prerequisite-' + [Guid]::NewGuid() + '.exe')
    try {
        (New-Object Net.WebClient).DownloadFile($url, $installer)
        $signature = Get-AuthenticodeSignature -LiteralPath $installer
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.GetNameInfo('SimpleName', $false) -ne 'Microsoft Corporation') {
            throw "Could not verify the Microsoft installer for $name."
        }
        $process = Start-Process -FilePath $installer -ArgumentList $options -WindowStyle Hidden -Wait -PassThru
        Write-Host "$name setup finished with code $($process.ExitCode)."
    } finally {
        if (Test-Path -LiteralPath $installer) { Remove-Item -LiteralPath $installer -Force }
    }
}

function Test-VisualCppRuntime {
    $system = [Environment]::GetFolderPath('System')
    foreach ($dll in @('msvcp140.dll','vcruntime140.dll','vcruntime140_1.dll')) {
        if (-not (Test-Path -LiteralPath (Join-Path $system $dll))) { return $false }
    }
    return $true
}
try {
    try { $locked = $mutex.WaitOne([TimeSpan]::FromMinutes(15)) }
    catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another Studio setup is still running.' }
    if (-not (Test-VisualCppRuntime)) {
        Install-MicrosoftRuntime 'Visual C++ x64' 'https://aka.ms/vc14/vc_redist.x64.exe' @('/install','/quiet','/norestart')
        if (-not (Test-VisualCppRuntime)) { throw 'Visual C++ setup needs Windows approval or a restart. Then open Studio again.' }
    }
    if (-not (Test-WebViewRuntime)) {
        Install-MicrosoftRuntime 'Edge WebView2' 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' @('/silent','/install')
        if (-not (Test-WebViewRuntime)) { throw 'WebView2 installation did not finish. Open Studio again to retry.' }
    }
    if (-not ((Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath $ready) -and (Get-Content -Raw -LiteralPath $ready).Trim() -eq $installId)) {
        Write-Host 'Preparing SingSingAI Studio. The first launch needs internet access.'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        New-Item -ItemType Directory -Force -Path $runtime | Out-Null
        if (-not (Test-Path -LiteralPath $python)) {
            $scratch = Join-Path $runtime ('python-install-' + [Guid]::NewGuid().ToString('N'))
            New-Item -ItemType Directory -Path $scratch | Out-Null
            try {
                $archive = Join-Path $scratch 'python.zip'
                $url = "https://api.nuget.org/v3-flatcontainer/python/$version/python.$version.nupkg"
                (New-Object Net.WebClient).DownloadFile($url, $archive)
                if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $pythonHash) {
                    throw 'Python download failed the SHA-256 check.'
                }
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                $expanded = Join-Path $scratch 'expanded'
                [IO.Compression.ZipFile]::ExtractToDirectory($archive, $expanded)
                Move-Item -LiteralPath (Join-Path $expanded 'tools') -Destination $pythonDir
            } finally {
                $scratchPath = [IO.Path]::GetFullPath($scratch)
                if ((Split-Path $scratchPath -Parent) -eq [IO.Path]::GetFullPath($runtime)) {
                    Remove-Item -LiteralPath $scratchPath -Recurse -Force
                }
            }
        }
        & $python -I -m pip --isolated --disable-pip-version-check install --no-input --index-url https://pypi.org/simple -r $deps -r $desktopDeps
        if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed. Open Studio again to retry.' }
        Set-Content -LiteralPath $ready -Value $installId -Encoding Ascii
    }
    $aiSetup = @('--desktop','--workers','12')
    if ($PrepareOnly) { $aiSetup += '--retry-gpu' }
    & $python (Join-Path $appDir 'scripts\bootstrap_runtime.py') @aiSetup
    if ($LASTEXITCODE -ne 0) {
        if ($PrepareOnly) { throw 'Local AI setup was interrupted. Opening Studio will resume the download.' }
        Write-Warning 'Local AI setup was interrupted. Opening Studio again will retry. The editor and configured cloud AI are available.'
    }
    if (-not $PrepareOnly) {
        $entry = Join-Path $appDir 'desktop.py'
        Start-Process -FilePath (Join-Path $pythonDir 'pythonw.exe') -ArgumentList @("`"$entry`"", '--project', "`"$appDir`"") -WorkingDirectory $appDir
    }
} catch {
    if (-not $PrepareOnly) {
        Add-Type -AssemblyName System.Windows.Forms
        [Windows.Forms.MessageBox]::Show($_.Exception.Message, 'SingSingAI Studio setup') | Out-Null
    }
    throw
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
