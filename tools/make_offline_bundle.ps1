# 폐쇄망용 묶음: 인터넷이 안 되는 PC에서 압축만 풀고 쓸 수 있도록
#   - 프로그램 파일 (일반용과 같은 규칙으로 고름: 키·녹화·개인 기록 제외)
#   - python\   : 설치가 필요 없는 휴대용 Python + 필요한 패키지를 미리 설치한 것
#   - browsers\ : 자동 실행용 Chromium
#   - setup.bat : 인터넷에서 아무것도 받지 않는 폐쇄망용 설치 파일로 바꿔 넣음
# 결과: dist\teamproject_폐쇄망용_<날짜>.zip
# 처음 한 번은 인터넷에서 받느라 몇 분 걸리고, 이후에는 dist\_offline_cache 를 다시 씀.
# 이 파일은 UTF-8(BOM)으로 저장해야 Windows PowerShell 5.1이 한글을 바르게 읽는다.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$PyVer = '3.12.10'   # 휴대용 Python 버전 (nuget.org의 공식 python 패키지 — 설치 프로그램 없이 폴더째 실행됨)

$dist = Join-Path $root 'dist'
$cache = Join-Path $dist '_offline_cache'
New-Item -ItemType Directory -Force $cache | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem

# 1) 프로그램 파일 — 일반용과 같은 고르기 규칙
Write-Host "[1/5] 프로그램 파일 고르는 중..."
& (Join-Path $PSScriptRoot 'make_github_zip.ps1') -StageOnly
$stage = Join-Path $dist 'teamproject_폐쇄망용'
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
Copy-Item -Recurse (Join-Path $dist 'teamproject_github') $stage
foreach ($n in @('배포_일반용_묶기.bat', '배포_폐쇄망용_묶기.bat')) {   # 묶는 도구는 받는 쪽에 필요 없음
    $p = Join-Path $stage $n
    if (Test-Path $p) { Remove-Item -Force $p }
}

# 2) 휴대용 Python + 패키지 (requirements.txt가 바뀔 때만 다시 만듦)
Write-Host "[2/5] 휴대용 Python과 패키지 준비 중..."
$pyCache = Join-Path $cache "python-$PyVer"
$marker = Join-Path $cache "python-$PyVer.req_hash"
$reqHash = (Get-FileHash (Join-Path $root 'requirements.txt')).Hash
if (-not (Test-Path (Join-Path $pyCache 'python.exe')) -or -not (Test-Path $marker) -or (Get-Content $marker) -ne $reqHash) {
    $nupkg = Join-Path $cache "python-$PyVer.nupkg"
    if (-not (Test-Path $nupkg)) {
        Write-Host "      Python $PyVer 받는 중..."
        Invoke-WebRequest "https://www.nuget.org/api/v2/package/python/$PyVer" -OutFile $nupkg -UseBasicParsing
    }
    $tmp = Join-Path $cache 'nupkg_extract'
    foreach ($d in @($pyCache, $tmp)) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($nupkg, $tmp)
    Move-Item (Join-Path $tmp 'tools') $pyCache
    Remove-Item -Recurse -Force $tmp
    Write-Host "      패키지 설치 중... (몇 분 걸릴 수 있음)"
    & (Join-Path $pyCache 'python.exe') -m pip install --disable-pip-version-check --no-warn-script-location -q -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw "패키지 설치 실패" }
    # 창 녹화용 접근성 기능 연결 파일을 미리 만들어 둠 (처음 실행 때 만들지 않도록)
    & (Join-Path $pyCache 'python.exe') -c "import uiautomation"
    if ($LASTEXITCODE -ne 0) { throw "uiautomation 준비 실패" }
    Set-Content -Path $marker -Value $reqHash -Encoding ascii
}

# 3) Chromium (이미 받아 두었으면 건너뜀)
Write-Host "[3/5] Chromium 준비 중..."
$brCache = Join-Path $cache 'browsers'
$env:PLAYWRIGHT_BROWSERS_PATH = $brCache
& (Join-Path $pyCache 'python.exe') -m playwright install chromium
$code = $LASTEXITCODE
Remove-Item Env:PLAYWRIGHT_BROWSERS_PATH
if ($code -ne 0) { throw "Chromium 받기 실패" }

# 4) 묶음에 넣기 + 폐쇄망용 설치 파일·안내
Write-Host "[4/5] 묶음에 넣는 중..."
Copy-Item -Recurse $pyCache (Join-Path $stage 'python')
Get-ChildItem -Recurse -Directory -Force (Join-Path $stage 'python') -Filter '__pycache__' | Remove-Item -Recurse -Force
Copy-Item -Recurse $brCache (Join-Path $stage 'browsers')
Copy-Item -Force (Join-Path $PSScriptRoot 'offline\setup.bat') (Join-Path $stage 'setup.bat')
Copy-Item -Force (Join-Path $PSScriptRoot 'offline\폐쇄망용_안내.txt') (Join-Path $stage '폐쇄망용_안내.txt')

$bad = Get-ChildItem -Recurse -File -Force $stage | Where-Object { $_.Name -eq '.env' -or $_.Name -eq 'mock.db' }
if ($bad) { throw "Blocked: secret or DB file found in bundle: $($bad.FullName)" }

# 5) 압축
Write-Host "[5/5] 압축하는 중... (용량이 커서 1~3분 걸림)"
$stamp = Get-Date -Format 'yyyyMMdd_HHmm'
$zip = Join-Path $dist "teamproject_폐쇄망용_$stamp.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
[System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip)

$size = [math]::Round((Get-Item $zip).Length / 1MB)
Write-Host ""
Write-Host "FOLDER=$stage"
Write-Host "ZIP=$zip  (${size}MB)"
