# 일반용 묶음: GitHub에 올릴 파일만 골라(.gitignore와 같은 규칙)
# dist\냥비서_일반용_<날짜>.zip 과 dist\냥비서_github\ (GitHub에 끌어다 놓는 폴더)를 만든다.
# -StageOnly: 폴더만 만들고 zip은 만들지 않음 (폐쇄망용 묶음이 같은 파일 고르기 규칙을 쓰려고 호출)
# 이 파일은 UTF-8(BOM)으로 저장해야 Windows PowerShell 5.1이 한글을 바르게 읽는다.
param([switch]$StageOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# python\, browsers\ 는 폐쇄망용 묶음을 푼 PC에만 있는 실행 파일 폴더 — 일반용에는 넣지 않음
$excludeDirs = '^(\.venv|python|browsers|portal_data|recordings|runs|uploads|staff|trash|profiles|dist|\.git|\.claude)(\\|$)|\\__pycache__(\\|$)|^__pycache__(\\|$)'
$files = Get-ChildItem -Recurse -File -Force | Where-Object {
    $r = $_.FullName.Substring($root.Length + 1)
    -not ($r -match $excludeDirs) -and
    $_.Name -ne '.env' -and $_.Extension -ne '.pyc' -and -not $_.Name.StartsWith('~$') -and
    $r -ne 'favorites.json' -and $r -ne 'manual_library.json' -and $r -ne 'manual_guide.json' -and
    $r -ne 'mock_system\mock.db' -and $r -ne 'eval\recordings_index.json' -and
    -not ($r -match '^macros\\.*\.json$') -and -not ($r -match '^manuals\\.*\.md$') -and
    -not ($r -match '^chains\\.*\.json$')
}

$dist = Join-Path $root 'dist'
$stage = Join-Path $dist '냥비서_github'
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage | Out-Null

foreach ($f in $files) {
    $rel = $f.FullName.Substring($root.Length + 1)
    $dest = Join-Path $stage $rel
    New-Item -ItemType Directory -Force (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $f.FullName -Destination $dest
}

# 안전 확인: 키·개인 데이터는 절대 묶음에 들어가면 안 됨
$bad = Get-ChildItem -Recurse -File -Force $stage | Where-Object { $_.Name -eq '.env' -or $_.Name -eq 'mock.db' }
if ($bad) { throw "Blocked: secret or DB file found in bundle: $($bad.FullName)" }

$size = [math]::Round(((Get-ChildItem -Recurse -File -Force $stage | Measure-Object Length -Sum).Sum) / 1KB)
if ($StageOnly) { Write-Host "STAGE=$stage  FILES=$($files.Count)"; return }

$stamp = Get-Date -Format 'yyyyMMdd_HHmm'
$zip = Join-Path $dist "냥비서_일반용_$stamp.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }   # 같은 분에 다시 묶으면 덮어쓰기
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip)

Write-Host ""
Write-Host "FILES=$($files.Count)  SIZE=${size}KB"
Write-Host "FOLDER=$stage"
Write-Host "ZIP=$zip"
