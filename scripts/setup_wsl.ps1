# Windows-side preparation for running the project inside WSL2 (run in an ELEVATED PowerShell).
# The spec prefers a dedicated Linux VM; WSL2 is the fallback on this Windows 11 host.
# Differences vs. a VM (cgroup delegation, kernel build) are recorded in docs/environment.md.
#
#   1. enables VirtualMachinePlatform + WSL (needs a REBOOT afterwards)
#   2. writes %USERPROFILE%\.wslconfig (backup kept) to force cgroup v2 only and size the VM
#   3. installs Ubuntu-24.04 (spec target OS) as a separate distro; existing distros untouched
param([switch]$FeaturesOnly, [int]$MemoryGB = 26, [int]$Processors = 16)
$ErrorActionPreference = "Stop"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw "Run this script from an elevated (Administrator) PowerShell."
}

dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
if ($FeaturesOnly) { Write-Host "Features enabled. REBOOT, then re-run without -FeaturesOnly."; exit 0 }

wsl.exe --update

$cfg = Join-Path $env:USERPROFILE ".wslconfig"
if (Test-Path $cfg) { Copy-Item $cfg "$cfg.bak-$(Get-Date -Format yyyyMMddHHmmss)" }
@"
[wsl2]
memory=${MemoryGB}GB
processors=$Processors
swap=0
# cgroup v2 only: WasmBox needs the unified hierarchy with threaded cpu controller
kernelCommandLine = cgroup_no_v1=all systemd.unified_cgroup_hierarchy=1
"@ | Out-File -Encoding ascii $cfg

wsl.exe --install -d Ubuntu-24.04 --no-launch
Write-Host "Now: wsl --shutdown ; wsl -d Ubuntu-24.04 ; inside it run:  sudo bash scripts/setup_tools.sh"
