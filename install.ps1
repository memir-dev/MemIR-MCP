$ErrorActionPreference = "Stop"
$repoUrl = "https://github.com/memir-dev/MemIR-MCP.git"
$toolsDir = Join-Path $env:USERPROFILE ".gemini\tools"
$targetDir = Join-Path $toolsDir "MemIR-MCP"
foreach ($legacyName in @("CodeModeAgy", "code-mode-antigravity")) {
    $legacyDir = Join-Path $toolsDir $legacyName
    if ((Test-Path -LiteralPath $legacyDir) -and -not (Test-Path -LiteralPath $targetDir)) {
        $targetDir = $legacyDir
        break
    }
}

New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null

if (Test-Path -LiteralPath (Join-Path $targetDir ".git")) {
    Write-Host "[MemIR-MCP] Updating existing checkout at $targetDir ..."
    git -C $targetDir pull --ff-only
} else {
    Write-Host "[MemIR-MCP] Cloning $repoUrl -> $targetDir ..."
    git clone $repoUrl $targetDir
}

python -u (Join-Path $targetDir "install_antigravity.py") --write @args
python -u (Join-Path $targetDir "install_antigravity.py") --doctor
