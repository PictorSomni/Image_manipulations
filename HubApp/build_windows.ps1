# Build de l app Hub (coquille) pour Windows -> %LOCALAPPDATA%\Programs\Hub
# + raccourcis menu Demarrer et Bureau. Prerequis : Python 3.14 (py), Build
# Tools avec "Developpement Desktop en C++" (MSVC, CMake, SDK Windows).
$ErrorActionPreference = "Continue"
# Flutter cree des liens symboliques : Mode developpeur ou admin obligatoire.
$t = "$env:TEMP\hub_lien_test"
cmd /c mklink "$t" "$PSCommandPath" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { "ECHEC : active le Mode developpeur de Windows (start ms-settings:developers), puis relance"; exit 1 }
Remove-Item $t -Force
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUTF8 = "1"; $env:TERM = "dumb"
$repo = Split-Path -Parent $PSScriptRoot
git -C $repo pull -q
git -C $repo --no-pager log -1 --oneline
$V = "$env:USERPROFILE\.hub_build_venv"
if (-not (Test-Path "$V\Scripts\flet.exe")) {
  py -3.14 -m venv $V
}
& "$V\Scripts\pip" -q install "flet[all]==1.2.0"
# Hors du depot : OneDrive verrouille les fichiers pendant la compilation.
$B = "$env:USERPROFILE\.hub_build"
Set-Location $env:USERPROFILE
Remove-Item -Recurse -Force $B -ErrorAction SilentlyContinue
if (Test-Path $B) { "ECHEC : $B est verrouille, Hub actuel garde tel quel"; exit 1 }
robocopy "$repo\HubApp" $B /E /XD "$repo\HubApp\build" /NFL /NDL /NJH /NJS /NP | Out-Null
Set-Location $B
& "$V\Scripts\flet" build windows --no-compile-packages --yes -v 2>&1 | Select-Object -Last 60
$code = $LASTEXITCODE
$src = "$B\build\windows"
$dst = "$env:LOCALAPPDATA\Programs\Hub"
if ($code -ne 0 -or -not (Test-Path "$src\hub.exe")) { "ECHEC : Hub actuel garde tel quel"; exit 1 }
while (Get-Process hub -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$dst\*" }) {
  Read-Host "Hub est ouvert : ferme-le puis appuie sur Entree"
}
Remove-Item -Recurse -Force $dst -ErrorAction SilentlyContinue
robocopy $src $dst /E /NFL /NDL /NJH /NJS /NP | Out-Null  # Copy-Item imbriquait
if ($LASTEXITCODE -ge 8) { "ECHEC : copie incomplete, ferme Hub et relance"; exit 1 }
$ws = New-Object -ComObject WScript.Shell
foreach ($d in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
  $s = $ws.CreateShortcut("$d\Hub.lnk"); $s.TargetPath = "$dst\hub.exe"; $s.WorkingDirectory = $dst; $s.Save()
}
"Compilation terminee : {0:N0} Mo" -f ((Get-ChildItem -Recurse $dst | Measure-Object Length -Sum).Sum / 1MB)
