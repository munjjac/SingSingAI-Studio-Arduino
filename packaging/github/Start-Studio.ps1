param([switch]$PrepareOnly)
$ErrorActionPreference = 'Stop'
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
try {
    try { $locked = $mutex.WaitOne([TimeSpan]::FromMinutes(15)) }
    catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another Studio setup is still running.' }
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
