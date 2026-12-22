# First sign-in setup of a Windows virtual machine made by devvm.py.
# Runs once, as the administrator account the answer file created, from the
# answer CD. Everything it does is listed here; it downloads nothing except
# what Windows itself fetches for its own OpenSSH feature.
$ErrorActionPreference = "Continue"
$log = "C:\allmachine-setup.log"
function Note($text) { "$(Get-Date -Format s) $text" | Tee-Object -FilePath $log -Append }
$media = Split-Path -Parent $MyInvocation.MyCommand.Path
Note "setup starting from $media"

# 1. Drivers and the QEMU guest agent, from the VirtIO driver CD if one is attached.
$tools = Get-PSDrive -PSProvider FileSystem | ForEach-Object { Join-Path $_.Root "virtio-win-guest-tools.exe" } | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($tools) {
    Note "installing guest tools from $tools"
    $run = Start-Process -FilePath $tools -ArgumentList "/install", "/passive", "/norestart" -Wait -PassThru
    Note "guest tools exit code $($run.ExitCode)"
} else {
    Note "no VirtIO driver CD found; the guest agent is not installed"
}

# 2. OpenSSH server, started with Windows, with PowerShell as its shell.
$ssh = Get-WindowsCapability -Online | Where-Object Name -like "OpenSSH.Server*"
if ($ssh.State -ne "Installed") {
    Note "adding the OpenSSH server feature"
    Add-WindowsCapability -Online -Name $ssh.Name | Out-Null
}
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
New-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell -Value "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -PropertyType String -Force | Out-Null
if (-not (Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -DisplayName "OpenSSH Server (sshd)" -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
}
# Windows adds that rule for private networks only, and a new machine's
# network starts out as public: without this, SSH is installed and unreachable.
Set-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -Profile Any -Enabled True

# 3. The keys that may sign in, readable by administrators and the system only.
$keys = Join-Path $media "authorized_keys"
if (Test-Path $keys) {
    $target = "C:\ProgramData\ssh\administrators_authorized_keys"
    Copy-Item $keys $target -Force
    icacls $target /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
    Note "authorized $((Get-Content $target | Measure-Object -Line).Lines) SSH key(s)"
}
# Keys only: the account's password does not open SSH.
$config = "C:\ProgramData\ssh\sshd_config"
if (Test-Path $config) {
    (Get-Content $config) -replace "^#?PasswordAuthentication.*", "PasswordAuthentication no" | Set-Content $config
    Restart-Service sshd
}

# 4. Remote Desktop on: this machine is used from elsewhere.
Set-ItemProperty -Path "HKLM:\System\CurrentControlSet\Control\Terminal Server" -Name fDenyTSConnections -Value 0
Enable-NetFirewallRule -DisplayGroup "Remote Desktop"
# Never sleep, hibernate or turn the screen off, on either power source, and
# never lock or blank after a while: a remote viewer should find it as it was left.
foreach ($source in "ac", "dc") {
    powercfg /change "standby-timeout-$source" 0
    powercfg /change "hibernate-timeout-$source" 0
    powercfg /change "monitor-timeout-$source" 0
    powercfg /change "disk-timeout-$source" 0
}
powercfg /hibernate off
# The screen saver and its lock, for this account and for new ones.
foreach ($hive in "HKCU:", "Registry::HKEY_USERS\.DEFAULT") {
    $desktop = "$hive\Control Panel\Desktop"
    Set-ItemProperty -Path $desktop -Name ScreenSaveActive -Value "0" -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $desktop -Name ScreenSaverIsSecure -Value "0" -ErrorAction SilentlyContinue
}
# No lock after the display would have gone idle (Settings calls it "require sign-in").
New-Item -Path "HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization" -Force | Out-Null
Set-ItemProperty -Path "HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization" -Name NoLockScreen -Value 1
Set-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System" -Name InactivityTimeoutSecs -Value 0
Note "sleep, hibernation and screen-off disabled"

# 5. The one automatic sign-in is used up; make sure no password stays in the registry.
$winlogon = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Remove-ItemProperty -Path $winlogon -Name DefaultPassword -ErrorAction SilentlyContinue
Set-ItemProperty -Path $winlogon -Name AutoAdminLogon -Value "0"

"ready $(Get-Date -Format s)" | Set-Content "C:\allmachine-ready.txt"
Note "setup finished"
