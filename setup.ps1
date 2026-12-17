<#
Sets up The Offline Ark on Windows 10 or 11. Safe to run again: it skips anything already done.

  1. Python packages (in search\.venv)
  2. Ollama and the AI models
  3. Kiwix libraries, newest editions, checked against their published checksums
  4. Optional starter manuals and the Gulf map pack
  5. The search index over your manuals and libraries

Run it by double-clicking "Set Up The Offline Ark.cmd", or from PowerShell:
  .\setup.ps1                        asks what to download
  .\setup.ps1 -Libraries Essentials  no questions about libraries (Essentials, Full or None)
#>
param(
    [ValidateSet('Ask', 'Essentials', 'Full', 'None')]
    [string]$Libraries = 'Ask',
    [string[]]$Only,            # download only these library name prefixes, e.g. zimgit-water_en_
    [switch]$SkipModels,
    [switch]$SkipManuals,
    [switch]$SkipMap,
    [switch]$SkipIndex,
    [switch]$Ocr,               # also download the model that reads scanned books
    [switch]$Yes,               # accept every default without asking
    [string]$AssetBase = 'https://github.com/gb050505/offline-wiki/releases/latest/download'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Root = $PSScriptRoot
$LibraryDir = Join-Path $Root 'library'
$ManualsDir = Join-Path $Root 'manuals'
$SearchDir = Join-Path $Root 'search'
$Kiwix = 'https://download.kiwix.org/zim'

# Essentials: medicine, first aid, water, food, shelter, knots, travel. Full adds Wikipedia summaries and iFixit.
$Catalogue = @(
    @{ Prefix = 'wikipedia_en_medicine_maxi_';       Folder = 'wikipedia';  Title = 'WikiMed (Wikipedia medicine)';  Pack = 'Essentials' },
    @{ Prefix = 'wikipedia_ar_medicine_maxi_';       Folder = 'wikipedia';  Title = 'WikiMed in Arabic';             Pack = 'Essentials' },
    @{ Prefix = 'zimgit-post-disaster_en_';          Folder = 'other';      Title = 'Post Disaster Resource Library'; Pack = 'Essentials' },
    @{ Prefix = 'zimgit-medicine_en_';               Folder = 'other';      Title = 'Medical Library';               Pack = 'Essentials' },
    @{ Prefix = 'irp.fas.org_en_military-medicine_'; Folder = 'zimit';      Title = 'Military Medicine';             Pack = 'Essentials' },
    @{ Prefix = 'nhs.uk_en_medicines_';              Folder = 'zimit';      Title = 'NHS Medicines A to Z';          Pack = 'Essentials' },
    @{ Prefix = 'zimgit-water_en_';                  Folder = 'other';      Title = 'Water Treatment Library';       Pack = 'Essentials' },
    @{ Prefix = 'zimgit-food-preparation_en_';       Folder = 'other';      Title = 'Food for Preppers';             Pack = 'Essentials' },
    @{ Prefix = 'usda-2015_en_';                     Folder = 'other';      Title = 'USDA Guide to Home Canning';    Pack = 'Essentials' },
    @{ Prefix = 'zimgit-knots_en_';                  Folder = 'other';      Title = 'Knots';                         Pack = 'Essentials' },
    @{ Prefix = 'wikipedia_en_knots_maxi_';          Folder = 'wikipedia';  Title = 'Knots by Wikipedia';            Pack = 'Essentials' },
    @{ Prefix = 'wikivoyage_en_all_nopic_';          Folder = 'wikivoyage'; Title = 'Wikivoyage';                    Pack = 'Essentials' },
    @{ Prefix = 'wikipedia_en_all_mini_';            Folder = 'wikipedia';  Title = 'Wikipedia summaries';           Pack = 'Full' },
    @{ Prefix = 'ifixit_en_all_';                    Folder = 'ifixit';     Title = 'iFixit repair guides';          Pack = 'Full' }
)

function Step($text) { Write-Host ''; Write-Host "== $text" -ForegroundColor Cyan }
function Note($text) { Write-Host "   $text" }
function Warn($text) { Write-Host "   $text" -ForegroundColor Yellow }

function Confirm-Choice($question, [bool]$default = $true) {
    if ($Yes) { return $default }
    $hint = if ($default) { '[Y/n]' } else { '[y/N]' }
    $answer = Read-Host "   $question $hint"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $default }
    return $answer.Trim().ToLower().StartsWith('y')
}

function Format-Size([double]$bytes) {
    if ($bytes -ge 1GB) { return '{0:N1} GB' -f ($bytes / 1GB) }
    return '{0:N0} MB' -f ($bytes / 1MB)
}

function Free-Space {
    return (New-Object System.IO.DriveInfo ([System.IO.Path]::GetPathRoot($Root))).AvailableFreeSpace
}

# ---------------------------------------------------------------- 1. Python
function Find-Python {
    $bundled = Join-Path $Root 'runtime\python\python.exe'
    if (Test-Path $bundled) { return $bundled }
    $venv = Join-Path $SearchDir '.venv\Scripts\python.exe'
    if (Test-Path $venv) { return $venv }
    return $null
}

function Find-SystemPython {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try { $candidates += (& py -3 -c 'import sys; print(sys.executable)' 2>$null) } catch { }
    }
    foreach ($name in 'python', 'python3') {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        # The Microsoft Store placeholder in WindowsApps only opens the Store, so it does not count.
        if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $candidates += $cmd.Source }
    }
    foreach ($exe in $candidates) {
        if (-not $exe) { continue }
        try {
            $ok = & $exe -c 'import sys; print(sys.version_info >= (3, 10))' 2>$null
            if ($ok -eq 'True') { return $exe }
        } catch { }
    }
    return $null
}

Step 'Python'
$Python = Find-Python
if ($Python) {
    Note "Using $Python"
} else {
    $system = Find-SystemPython
    if (-not $system) {
        Warn 'Python 3.10 or newer is needed.'
        if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Confirm-Choice 'Install Python 3.12 with winget now?')) {
            winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
            Warn 'Python is installed. Close this window and run setup again so Windows can find it.'
        } else {
            Warn 'Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"), then run setup again.'
        }
        exit 1
    }
    Note "Creating search\.venv with $system"
    & $system -m venv (Join-Path $SearchDir '.venv')
    $Python = Join-Path $SearchDir '.venv\Scripts\python.exe'
}
if ($Python -like '*\.venv\*') {
    & $Python -m pip install --quiet --disable-pip-version-check -r (Join-Path $Root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { Warn 'Installing the Python packages failed. See the messages above.'; exit 1 }
}
& $Python -c 'import libzim, pymupdf, numpy' 2>$null
if ($LASTEXITCODE -ne 0) { Warn 'The Python packages libzim, pymupdf and numpy are missing.'; exit 1 }
Note 'Python packages are ready.'

# ---------------------------------------------------------------- 2. Ollama and models
$Portable = Test-Path (Join-Path $Root 'runtime\ollama\ollama.exe')
$OllamaUrl = 'http://127.0.0.1:11434'

function Find-Ollama {
    $installed = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path $installed) { return $installed }
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Test-Ollama {
    try { Invoke-RestMethod "$OllamaUrl/api/version" -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}

Step 'Ollama and the AI models'
if ($Portable) {
    Note 'This kit carries its own Ollama and models (runtime and models folders), so nothing is installed.'
} elseif ($SkipModels) {
    Note 'Skipped (-SkipModels).'
} else {
    $Ollama = Find-Ollama
    if (-not $Ollama) {
        if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Confirm-Choice 'Ollama runs the AI on this computer. Install it with winget now?')) {
            winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
            $Ollama = Find-Ollama
        }
        if (-not $Ollama) {
            Warn 'Install Ollama from https://ollama.com/download, then run setup again.'
            exit 1
        }
    }
    Note "Using $Ollama"

    # A compressed cache lets the model hold four times more conversation in the same graphics memory.
    if ($env:OLLAMA_FLASH_ATTENTION -ne '1' -or $env:OLLAMA_KV_CACHE_TYPE -ne 'q8_0') {
        if (Confirm-Choice 'Turn on Ollama''s memory-saving settings for your user account (recommended)?') {
            [Environment]::SetEnvironmentVariable('OLLAMA_FLASH_ATTENTION', '1', 'User')
            [Environment]::SetEnvironmentVariable('OLLAMA_KV_CACHE_TYPE', 'q8_0', 'User')
            $env:OLLAMA_FLASH_ATTENTION = '1'; $env:OLLAMA_KV_CACHE_TYPE = 'q8_0'
            Note 'Done. They apply the next time Ollama starts.'
        }
    }

    if (-not (Test-Ollama)) {
        Note 'Starting Ollama...'
        Start-Process -FilePath $Ollama -ArgumentList 'serve' -WindowStyle Hidden
        for ($i = 0; $i -lt 30 -and -not (Test-Ollama); $i++) { Start-Sleep -Seconds 1 }
        if (-not (Test-Ollama)) { Warn 'Ollama did not start. Open the Ollama app once, then run setup again.'; exit 1 }
    }

    $models = @('qwen3:8b', 'qwen3-embedding:0.6b')
    if ($Ocr) { $models += 'glm-ocr' }
    Note 'Downloading the models (about 6 GB the first time, much less if you already have them).'
    foreach ($m in $models) {
        & $Ollama pull $m
        if ($LASTEXITCODE -ne 0) { Warn "Could not download $m. Check the internet connection and run setup again."; exit 1 }
    }
    & $Ollama create survival -f (Join-Path $Root 'ollama\Modelfile')
    if ($LASTEXITCODE -ne 0) { Warn 'Could not create the survival model.'; exit 1 }
    Note 'The AI is ready.'
}

# ---------------------------------------------------------------- 3. Kiwix libraries
$Listings = @{}
function Get-Newest($entry) {
    $folder = $entry.Folder
    if (-not $Listings.ContainsKey($folder)) {
        $Listings[$folder] = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 "$Kiwix/$folder/").Content
    }
    $pattern = 'href="(' + [regex]::Escape($entry.Prefix) + '\d{4}-\d{2}[a-z]?\.zim)"'
    $names = [regex]::Matches($Listings[$folder], $pattern) | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique
    if (-not $names) { return $null }
    return @($names)[-1]
}

function Save-Library($entry) {
    $have = Get-ChildItem -LiteralPath $LibraryDir -Filter "$($entry.Prefix)*.zim" -ErrorAction SilentlyContinue
    if ($have) { Note "$($entry.Title): already here ($($have[0].Name))"; return }
    $name = Get-Newest $entry
    if (-not $name) { Warn "$($entry.Title): not found on the Kiwix server, skipped."; return }
    $url = "$Kiwix/$($entry.Folder)/$name"
    $part = Join-Path $LibraryDir "$name.part"
    $final = Join-Path $LibraryDir $name
    Note "$($entry.Title): downloading $name"
    # -C - resumes a broken download, -R keeps the server's date so the app sees a finished file.
    & curl.exe -L --fail --progress-bar -C - -R -o $part $url
    if ($LASTEXITCODE -ne 0) { Warn "Download failed. Run setup again to resume it."; return }
    $expected = $null
    try { $expected = ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 "$url.sha256").Content -split '\s+')[0] } catch { }
    if ($expected) {
        $actual = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash
        if ($actual -ne $expected.ToUpper()) {
            Remove-Item -LiteralPath $part
            Warn 'The file did not match its published checksum and was deleted. Run setup again.'
            return
        }
    } else {
        Warn 'No checksum was published for this file, so it was not verified.'
    }
    Move-Item -LiteralPath $part -Destination $final
}

Step 'Kiwix libraries'
New-Item -ItemType Directory -Force -Path $LibraryDir | Out-Null
$choice = $Libraries
if ($Only) {
    $choice = 'Only'
} elseif ($choice -eq 'Ask') {
    if ($Yes) {
        $choice = 'Essentials'
    } else {
        Note '1. Essentials: medicine, first aid, water, food, shelter, knots, travel (about 3.5 GB)'
        Note '2. Full: Essentials plus Wikipedia summaries and iFixit repair guides (about 21 GB)'
        Note '3. None for now'
        $pick = Read-Host '   Choose 1, 2 or 3 [1]'
        $choice = switch ($pick) { '2' { 'Full' } '3' { 'None' } default { 'Essentials' } }
    }
}
$wanted = switch ($choice) {
    'Only'       { $Catalogue | Where-Object { $p = $_.Prefix; $Only | Where-Object { $p -like "$_*" } } }
    'Essentials' { $Catalogue | Where-Object { $_.Pack -eq 'Essentials' } }
    'Full'       { $Catalogue }
    default      { @() }
}
if ($wanted) {
    $needGb = if ($choice -eq 'Full') { 21 } elseif ($choice -eq 'Essentials') { 3.5 } else { 0 }
    if ((Free-Space) -lt $needGb * 1GB) { Warn ("Only {0} free on this drive. Some downloads may not fit." -f (Format-Size (Free-Space))) }
    foreach ($entry in $wanted) { Save-Library $entry }
} else {
    Note 'No libraries downloaded. Add .zim files to the library folder at any time.'
}

# ---------------------------------------------------------------- 4. Starter manuals and map
function Get-Asset($name) {
    $tmp = Join-Path $env:TEMP "offline-ark-$name"
    if (Test-Path -LiteralPath $AssetBase) {
        Copy-Item -LiteralPath (Join-Path $AssetBase $name) -Destination $tmp -Force
    } else {
        & curl.exe -L --fail --progress-bar -o $tmp "$AssetBase/$name"
        if ($LASTEXITCODE -ne 0) { return $null }
    }
    return $tmp
}

Step 'Starter manuals'
$starter = Join-Path $ManualsDir 'Starter manuals'
if (Test-Path -LiteralPath $starter) {
    Note 'Already here.'
} elseif ($SkipManuals) {
    Note 'Skipped (-SkipManuals).'
} elseif (Confirm-Choice 'Add five public-release manuals (first aid, survival, heat illness, radiation, venomous animals; about 31 MB)?') {
    $zip = Get-Asset 'starter-manuals.zip'
    if ($zip) { Expand-Archive -LiteralPath $zip -DestinationPath $ManualsDir -Force; Remove-Item -LiteralPath $zip; Note 'Added to manuals\Starter manuals.' }
    else { Warn 'Could not download the starter manuals.' }
}

Step 'Gulf map'
if (Test-Path -LiteralPath (Join-Path $SearchDir 'static\map\regions.json')) {
    Note 'Already here.'
} elseif ($SkipMap) {
    Note 'Skipped (-SkipMap).'
} elseif (Confirm-Choice 'Add the offline map of Bahrain, Qatar, Riyadh, the Eastern Province and Gulf main roads, with directions (about 55 MB download)?') {
    $zip = Get-Asset 'map-pack.zip'
    if ($zip) { Expand-Archive -LiteralPath $zip -DestinationPath $SearchDir -Force; Remove-Item -LiteralPath $zip; Note 'Map installed.' }
    else { Warn 'Could not download the map pack.' }
}

# ---------------------------------------------------------------- 5. Search index
Step 'Search index'
if ($SkipIndex) {
    Note 'Skipped (-SkipIndex).'
} else {
    Note 'Reading your manuals and the PDFs inside the libraries. The first run can take a while; later runs only read new files.'
    Push-Location $SearchDir
    try {
        & $Python index_books.py
        if (-not $Portable -and -not $SkipModels) {
            Note 'Building the meaning-based search (uses the AI on the graphics card)...'
            & $Python embeddings.py
        }
    } finally { Pop-Location }
}

Step 'Done'
Note 'Double-click "Open The Offline Ark.cmd" to start. START HERE.html explains everything.'
if (-not $Ocr) { Note 'Scanned books: run setup with -Ocr once, then "Read Scanned Books.cmd" to make them searchable.' }
