[CmdletBinding()]
param(
    [string] $Python = 'python',
    [string] $OutputDirectory = 'dist',
    [switch] $SkipTests
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (Test-Path -LiteralPath (Join-Path $OutputDirectory 'VeraNOC')) {
        throw 'The destination already contains a build. Choose a new -OutputDirectory to keep it intact.'
    }
    if ($env:OS -ne 'Windows_NT') { throw 'Build the Windows package on Windows.' }
    & $Python -c "import struct,sys; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8, 'Use 64-bit Python 3.12.'"
    if ($LASTEXITCODE) { throw 'The build interpreter check failed.' }

    if (-not $SkipTests) {
        $runName = [Guid]::NewGuid().ToString('N')
        $env:QT_QPA_PLATFORM = 'offscreen'
        $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
        New-Item -ItemType Directory -Force -Path 'qa' | Out-Null
        & $Python -X utf8 -m pytest -q --tb=short "--basetemp=qa/tests-$runName" tests
        if ($LASTEXITCODE) { throw 'Offline tests failed.' }
    }
    & $Python -X utf8 -m tools.release_assets
    if ($LASTEXITCODE) { throw 'Could not compile local resources.' }
    & $Python -X utf8 -m PyInstaller --distpath $OutputDirectory --workpath build/freeze packaging/VeraNOC.spec
    if ($LASTEXITCODE) { throw 'PyInstaller failed.' }
    $bundle = Join-Path $OutputDirectory 'VeraNOC'
    & $Python -X utf8 -m tools.check_package $bundle
    if ($LASTEXITCODE) { throw 'Package verification failed.' }
    foreach ($item in 'OPERATOR_GUIDE.md', 'KNOWN_LIMITATIONS.md') {
        if (Test-Path -LiteralPath $item) { Copy-Item -LiteralPath $item -Destination $bundle }
    }
    $zip = Join-Path $OutputDirectory 'VeraNOC-1.0-windows-x64.zip'
    Compress-Archive -LiteralPath $bundle -DestinationPath $zip -CompressionLevel Optimal
    Get-FileHash -Algorithm SHA256 -LiteralPath $zip
} finally {
    Pop-Location
}
