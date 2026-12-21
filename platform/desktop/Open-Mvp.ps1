# The local operator supplies a private network transport. Neither SSH paths
# nor the VM address enter the Electron configuration or the application.
param([switch]$VerifyOnly, [switch]$Web)
$ErrorActionPreference = 'Stop'
function Assert-PrivateAgentProfile($ProfileConfig) {
    # StrictMode is inherited from Upgrade-Workspace. Fields from other login
    # modes must be absent, so check the schema before accessing properties.
    $expected = @('deviceLogin', 'url', 'loginCA', 'ca')
    $keys = @($ProfileConfig.PSObject.Properties.Name)
    if ($keys.Count -ne $expected.Count) { throw 'Invalid private profile' }
    foreach ($name in $expected) {
        if ($keys -cnotcontains $name -or $ProfileConfig.$name -isnot [string] -or
            [string]::IsNullOrWhiteSpace($ProfileConfig.$name)) { throw 'Invalid private profile' }
    }
    if ($ProfileConfig.url -cne 'https://127.0.0.1:37143' -or
        $ProfileConfig.deviceLogin -cne 'https://127.0.0.1:37146/v1/device/token') {
        throw 'Invalid private profile'
    }
}
function Start-PrivateAgentNetwork($Connection, [switch]$WebClient) {
    $edgePort = if ($WebClient) {37153} else {37143}
    $loginPort = if ($WebClient) {37156} else {37146}
    $server = [string]$Connection.destination
    if ($server -notmatch '^[a-z_][a-z0-9_-]{0,31}@[a-z0-9.][a-z0-9.-]{0,240}$') { throw 'Invalid host' }
    $keyPath = (Resolve-Path -LiteralPath $Connection.identity -ErrorAction Stop).Path
    if ($keyPath -match '["\r\n]' -or !(Test-Path -LiteralPath $keyPath -PathType Leaf)) { throw 'Invalid key path' }
    $ssh = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh.exe'
    $argv = @('-F','none','-N','-T','-o','BatchMode=yes','-o','IdentitiesOnly=yes',
        '-o','ExitOnForwardFailure=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=12',
        '-o','ForwardAgent=no','-o','ServerAliveInterval=10','-o','ServerAliveCountMax=2',
        '-i',('"'+$keyPath+'"'),'-L',("127.0.0.1:{0}:127.0.0.1:27143" -f $edgePort),
        '-L',("127.0.0.1:{0}:127.0.0.1:27146" -f $loginPort),$server)
    # Do not allocate a console, including on reconnect. A hidden window alone
    # can still flash while Windows initializes its console host.
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $ssh
    $start.Arguments = $argv -join ' '
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $proc = [System.Diagnostics.Process]::Start($start)
    if ($null -eq $proc) { throw 'Unable to start connection' }
    try {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        while (!$proc.HasExited -and $watch.Elapsed.TotalSeconds -lt 19) {
            $ports = @(Get-NetTCPConnection -State Listen -OwningProcess $proc.Id -ErrorAction SilentlyContinue |
                Where-Object { $_.LocalAddress -eq '127.0.0.1' } |
                Select-Object -ExpandProperty LocalPort)
            if (($ports -contains $edgePort) -and ($ports -contains $loginPort) -and !$proc.HasExited) {
                return $proc
            }
            Start-Sleep -Milliseconds 180
        }
        throw 'Network unavailable'
    } catch {
        Stop-PrivateAgentNetwork $proc
        throw
    }
}
function Stop-PrivateAgentNetwork($ConnectionProcess) {
    if ($null -ne $ConnectionProcess -and !$ConnectionProcess.HasExited) {
        $ConnectionProcess.Kill()
        [void]$ConnectionProcess.WaitForExit(3000)
    }
}
if ($MyInvocation.InvocationName -eq '.') { return }

$first = $false
$mutexName = if ($Web) {'Local\PersonalAgentMvpPrivateWeb'} else {'Local\PersonalAgentMvpPrivateDesktop'}
$mutex = New-Object System.Threading.Mutex($true,$mutexName, [ref]$first)
if (!$first) {
    $mutex.Dispose()
    if ($VerifyOnly) { throw 'The MVP is already active' }
    if ($Web) { return }
    $shell = New-Object -ComObject WScript.Shell
    $folder = Join-Path $env:LOCALAPPDATA 'PersonalAgent\HermesDesktop-MVP-*\Hermes.exe'
    $desktop = Get-Process -Name Hermes -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 -and $_.Path -like $folder } | Select-Object -First 1
    if ($desktop) { [void]$shell.AppActivate([int]$desktop.Id) }
    return
}
$network = $null
try {
    $dir = Join-Path $env:LOCALAPPDATA 'PersonalAgent'
    $settings = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'network.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($settings.release -notmatch '^HermesDesktop-MVP-[a-z0-9-]+$') { throw 'Invalid release' }
    $app = Join-Path $dir $settings.release
    $marker = Get-Content -LiteralPath (Join-Path $app 'resources\platform-release.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($marker.target -ne 'gateway-mvp' -or $marker.delivery -notin @('mock-only','reviewed-report-v1')) { throw 'Invalid target' }
    if ($marker.delivery -eq 'reviewed-report-v1' -and ($marker.default_external_send -ne $false -or
        $marker.capabilities -notcontains 'workspace-v1' -or $marker.profile -ne 'SafeTrial')) { throw 'Unexpected delivery policy' }
    if ($Web -and $marker.delivery -ne 'reviewed-report-v1') { throw 'Web client missing' }
    $profileName = if ($Web) {'MvpCheckProfile'} else {'MvpProfile'}
    $homeName = if ($Web) {'MvpCheckHome'} else {'MvpHome'}
    $env:PA_JOINT_QA_PROFILE = Join-Path $dir $profileName
    $env:PA_JOINT_QA_HOME = Join-Path $dir $homeName
    $env:PA_PLATFORM_CONFIG = Join-Path $env:PA_JOINT_QA_PROFILE 'gateway-client.json'
    $config = Get-Content -LiteralPath $env:PA_PLATFORM_CONFIG -Encoding UTF8 -Raw | ConvertFrom-Json
    Assert-PrivateAgentProfile $config
    foreach ($ext in @('bin','crt')) {
        if (!(Test-Path -LiteralPath (Join-Path $env:PA_JOINT_QA_PROFILE "mvp-device-v1.$ext") -PathType Leaf)) {
            throw 'Missing device registration'
        }
    }
    $network = Start-PrivateAgentNetwork $settings -WebClient:$Web
    if ($VerifyOnly) {
        Write-Output 'MVP profile and both private listeners ready'
        return
    }
    $launch = @{ FilePath=(Join-Path $app 'Hermes.exe'); WorkingDirectory=$app; WindowStyle='Normal'; PassThru=$true }
    if ($Web) { $launch.ArgumentList=@('--pa-web-trial','--pa-mvp-web') }
    # Exit code 42 requests a clean sign-in process after logout/password rotation.
    do {
        $window = Start-Process @launch
        while (!$window.WaitForExit(1500)) {
            if ($network.HasExited) {
                try { $network = Start-PrivateAgentNetwork $settings -WebClient:$Web }
                catch { [void]$window.WaitForExit(5000) }
            }
        }
    } while (!$Web -and $window.ExitCode -eq 42)
} catch {
    if ($VerifyOnly) { throw }
    $shell = New-Object -ComObject WScript.Shell
    [void]$shell.Popup('暂时无法启动小团。请检查网络连接和设备授权后重试。', 25, '小团', 48)
    exit 1
} finally {
    Stop-PrivateAgentNetwork $network
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
