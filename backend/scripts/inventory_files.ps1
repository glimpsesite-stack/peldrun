# backend/scripts/inventory_files.ps1
#
# Prints three groups of source files under a given root:
#   1. EMPTY  -- 0 bytes or whitespace only (never written)
#   2. STUB   -- Python files that parse but contain only imports,
#                docstrings, and comments (placeholders)
#   3. CODE   -- files that contain executable definitions or
#                non-trivial content
#
# Why AST for Python and byte-check for the rest:
#   * A .py file that is only a module docstring looks "non-empty"
#     to a byte-count check but is functionally a placeholder.
#   * A .md or .toml file has no concept of "code" beyond bytes, so
#     a simple whitespace test is correct there.
#
# Usage:
#   .\scripts\inventory_files.ps1
#   .\scripts\inventory_files.ps1 -Root "omweb\automation"
#   .\scripts\inventory_files.ps1 -Root "omweb\automation" -SaveTo "inventory.txt"

param(
    [string]$Root = "..\omweb\automation",
    [string]$SaveTo = "",
    [switch]$PythonOnly
)

$ErrorActionPreference = "Stop"

try {
    $rootResolved = Resolve-Path $Root -ErrorAction Stop
} catch {
    Write-Host "ERROR: root '$Root' does not exist." -ForegroundColor Red
    exit 1
}

$rootPath = $rootResolved.Path
$rootLen  = $rootPath.Length + 1

Write-Host "Scanning: $rootPath" -ForegroundColor Cyan
Write-Host ""

# ---------------------------------------------------------------------------
# 1. Enumerate files
# ---------------------------------------------------------------------------

$allowedExt = if ($PythonOnly) { @('.py') } else {
    @('.py', '.md', '.toml', '.ini', '.cfg', '.txt', '.json', '.yaml', '.yml')
}

$allFiles = Get-ChildItem -Path $rootPath -Recurse -File |
    Where-Object {
        $allowedExt -contains $_.Extension -and
        $_.FullName -notmatch '\\__pycache__\\' -and
        $_.FullName -notmatch '\\pytest_cache\\' -and
        $_.FullName -notmatch '\\\.venv\\' -and
        $_.FullName -notmatch '\\\.pytest_cache\\'
    }

if ($allFiles.Count -eq 0) {
    Write-Host "No matching files found under $rootPath." -ForegroundColor Yellow
    exit 0
}

# ---------------------------------------------------------------------------
# 2. Python classification (single subprocess, batched)
# ---------------------------------------------------------------------------

$pyFiles = @($allFiles | Where-Object { $_.Extension -eq '.py' })

$pyEmpty = @()
$pyStub  = @()
$pyCode  = @()
$pyError = @()

if ($pyFiles.Count -gt 0) {
    $classifier = @'
import ast, sys

paths = sys.stdin.read().split(chr(10))
for p in paths:
    if not p.strip():
        continue
    try:
        with open(p, "r", encoding="utf-8") as f:
            src = f.read()
        if not src.strip():
            print(p + "\tEMPTY")
            continue
        tree = ast.parse(src)
        has_real = False
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if (isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                continue  # module docstring
            has_real = True
            break
        print(p + "\t" + ("CODE" if has_real else "STUB"))
    except Exception as e:
        print(p + "\tERROR:" + type(e).__name__)
'@

    $pyList = ($pyFiles | ForEach-Object { $_.FullName }) -join "`n"
    $results = $pyList | & python -c $classifier

    foreach ($line in $results) {
        if ($line -notmatch "`t") { continue }
        $parts = $line -split "`t", 2
        $path  = $parts[0]
        $cls   = $parts[1]
        switch -Wildcard ($cls) {
            'EMPTY' { $pyEmpty += $path }
            'STUB'  { $pyStub  += $path }
            'CODE'  { $pyCode  += $path }
            default { $pyError += "$path  ->  $cls" }
        }
    }
}

# ---------------------------------------------------------------------------
# 3. Non-Python classification (byte check)
# ---------------------------------------------------------------------------

$nonPy = @($allFiles | Where-Object { $_.Extension -ne '.py' })
$nonPyEmpty = @()
$nonPyCode  = @()

foreach ($f in $nonPy) {
    $raw = [System.IO.File]::ReadAllText($f.FullName)
    if ([string]::IsNullOrWhiteSpace($raw)) {
        $nonPyEmpty += $f.FullName
    } else {
        $nonPyCode  += $f.FullName
    }
}

# ---------------------------------------------------------------------------
# 4. Combine
# ---------------------------------------------------------------------------

$emptyAll = @($pyEmpty + $nonPyEmpty)
$stubAll  = @($pyStub)
$codeAll  = @($pyCode + $nonPyCode)

# ---------------------------------------------------------------------------
# 5. Render
# ---------------------------------------------------------------------------

$lines = New-Object System.Collections.Generic.List[string]

function Emit([string]$text, [string]$color) {
    $lines.Add($text) | Out-Null
    Write-Host $text -ForegroundColor $color
}

function Section([string]$label, [array]$files, [string]$color) {
    Emit "" $color
    Emit ("=" * 80) $color
    Emit "$label  ($($files.Count))" $color
    Emit ("=" * 80) $color
    if ($files.Count -eq 0) {
        Emit "  (none)" "DarkGray"
        return
    }
    $files | Sort-Object | ForEach-Object {
        $rel = $_.Substring($rootLen)
        $size = ""
        try { $size = (Get-Item $_).Length } catch {}
        Emit ("  {0,-72}  [{1} B]" -f $rel, $size) $color
    }
}

Section "[EMPTY]  0 bytes / whitespace only - never written" $emptyAll "Red"
Section "[STUB]   Python placeholders - imports/docstring only, no code" $stubAll "Yellow"
Section "[CODE]   Files with executable content" $codeAll "Green"

if ($pyError.Count -gt 0) {
    Section "[PARSE ERROR]  AST could not parse - inspect manually" $pyError "Magenta"
}

Emit "" "Cyan"
Emit ("=" * 80) "Cyan"
Emit "SUMMARY" "Cyan"
Emit ("=" * 80) "Cyan"
Emit ("  Empty:   {0,4}" -f $emptyAll.Count) "Red"
Emit ("  Stub:    {0,4}" -f $stubAll.Count)  "Yellow"
Emit ("  Code:    {0,4}" -f $codeAll.Count)  "Green"
if ($pyError.Count -gt 0) {
    Emit ("  Errors:  {0,4}" -f $pyError.Count) "Magenta"
}
Emit ("  Total:   {0,4}" -f ($emptyAll.Count + $stubAll.Count + $codeAll.Count)) "Cyan"

# ---------------------------------------------------------------------------
# 6. Optional file output
# ---------------------------------------------------------------------------

if ($SaveTo -ne "") {
    $lines -join [Environment]::NewLine | Out-File -FilePath $SaveTo -Encoding UTF8
    Write-Host ""
    Write-Host "Saved to: $SaveTo" -ForegroundColor Cyan
}
