param(
    [Parameter(Mandatory=$true)][string]$FirstId,
    [Parameter(Mandatory=$true)][string]$SecondId,
    [Parameter(Mandatory=$true)][string]$Directory
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[ComImport, Guid("905A0FE0-BC53-11DF-8C49-001E4FC686DA"), InterfaceType(ComInterfaceType.InterfaceIsIInspectable)]
interface ICameraBuffer { uint Capacity { get; } uint Length { get; set; } }
[ComImport, Guid("905A0FEF-BC53-11DF-8C49-001E4FC686DA"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ICameraBufferBytes { IntPtr GetBuffer(); }
public static class CameraJpeg {
    public static byte[] Copy(object buffer) {
        uint size = ((ICameraBuffer)buffer).Length;
        if (size == 0 || size > 20 * 1024 * 1024) throw new InvalidOperationException("Invalid compressed frame size.");
        byte[] result = new byte[size];
        Marshal.Copy(((ICameraBufferBytes)buffer).GetBuffer(), result, 0, result.Length);
        return result;
    }
}
'@
[void][Windows.Devices.Enumeration.DeviceInformation,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
[void][Windows.Devices.Enumeration.DeviceInformationCollection,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
[void][Windows.Devices.Enumeration.DeviceClass,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.MediaCapture,Windows.Media.Capture,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.MediaCaptureInitializationSettings,Windows.Media.Capture,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.StreamingCaptureMode,Windows.Media.Capture,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.MediaCaptureSharingMode,Windows.Media.Capture,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.Frames.MediaFrameReader,Windows.Media.Capture,ContentType=WindowsRuntime]
[void][Windows.Media.Capture.Frames.MediaFrameReaderStartStatus,Windows.Media.Capture,ContentType=WindowsRuntime]
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 }
$resultTask = $methods | Where-Object { $_.IsGenericMethodDefinition -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation?1' } | Select-Object -First 1
$actionTask = $methods | Where-Object { !$_.IsGenericMethod -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
function Await-Operation($op, [Type]$type) {
    if ($type) { $task = $resultTask.MakeGenericMethod($type).Invoke($null, @($op)) }
    else { $task = $actionTask.Invoke($null, @($op)) }
    if (!$task.Wait(8000)) { throw 'Timed out waiting for the external camera.' }
    return $task.GetAwaiter().GetResult()
}
function RelativeSeconds { return [Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency }
$captures = @()
$readers = @()
$frames = @()
try {
    if ($FirstId -eq $SecondId) { throw 'Two distinct external camera IDs are required.' }
    $all = Await-Operation ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync([Windows.Devices.Enumeration.DeviceClass]::VideoCapture)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
    foreach ($id in @($FirstId, $SecondId)) {
        if ($id -notlike 'USB\VID_09DA&PID_2695&MI_00\*') { throw 'Expected a commissioned A4tech PnP camera ID.' }
        $interfacePrefix = '\\?\' + $id.Replace('\', '#') + '#{'
        $assigned = @($all | Where-Object { $_.Name -eq 'A4tech FHD 1080P PC Camera' -and $_.Id.StartsWith($interfacePrefix, [StringComparison]::OrdinalIgnoreCase) })
        if ($assigned.Count -ne 1) { throw "Assigned A4tech camera unavailable: $id" }
        $settings = New-Object Windows.Media.Capture.MediaCaptureInitializationSettings
        $settings.VideoDeviceId = $assigned[0].Id
        $settings.StreamingCaptureMode = [Windows.Media.Capture.StreamingCaptureMode]::Video
        $settings.MemoryPreference = [Windows.Media.Capture.MediaCaptureMemoryPreference,Windows.Media.Capture,ContentType=WindowsRuntime]::Cpu
        $settings.SharingMode = [Windows.Media.Capture.MediaCaptureSharingMode]::SharedReadOnly
        $capture = New-Object Windows.Media.Capture.MediaCapture
        $captures += $capture
        $null = Await-Operation ($capture.InitializeAsync($settings))
        $sources = @($capture.FrameSources | ForEach-Object { $_.Value } | Where-Object {
            $_.Info.SourceKind -eq 'Color' -and $_.CurrentFormat.Subtype -eq 'MJPG' -and
            $_.CurrentFormat.VideoFormat.Width -eq 1920 -and $_.CurrentFormat.VideoFormat.Height -eq 1080
        })
        $active = $false
        foreach ($source in $sources) {
            $reader = Await-Operation ($capture.CreateFrameReaderAsync($source)) ([Windows.Media.Capture.Frames.MediaFrameReader])
            $readers += $reader
            if ((Await-Operation ($reader.StartAsync()) ([Windows.Media.Capture.Frames.MediaFrameReaderStartStatus])) -eq 'Success') {
                $active = $true
                break
            }
            $reader.Dispose()
            $readers = @($readers | Where-Object { $_ -ne $reader })
        }
        if (!$active) { throw "Assigned camera has no shared Full HD MJPEG stream: $id" }
    }
    $start = RelativeSeconds
    $deadline = $start + 5.0
    while ((RelativeSeconds) -lt $deadline) {
        $frames = @($readers[0].TryAcquireLatestFrame(), $readers[1].TryAcquireLatestFrame())
        $valid = @($frames | Where-Object { $_ -and $_.BufferMediaFrame.Buffer -and $null -ne $_.SystemRelativeTime })
        if ($valid.Count -eq 2) {
            $ticks = @($frames[0].SystemRelativeTime.Ticks, $frames[1].SystemRelativeTime.Ticks)
            $t0 = $ticks[0] / 1e7
            $t1 = $ticks[1] / 1e7
            $read = RelativeSeconds
            if ([Math]::Min($t0,$t1) -ge $start -and [Math]::Abs($t1 - $t0) -le 0.10 -and
                [Math]::Max($t0,$t1) -le $read + 0.02 -and $read - [Math]::Min($t0,$t1) -lt 0.5) {
                $offset = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0 - $read
                for ($i=0; $i -lt 2; $i++) {
                    $bytes = [CameraJpeg]::Copy($frames[$i].BufferMediaFrame.Buffer)
                    [IO.File]::WriteAllBytes((Join-Path $Directory ('camera-{0}.jpg' -f ($i+1))), $bytes)
                }
                @{frame_times=@(($t0 + $offset),($t1 + $offset)); system_relative_ticks_100ns=$ticks} | ConvertTo-Json -Compress
                return
            }
        }
        foreach ($frame in $frames) { if ($frame) { $frame.Dispose() } }
        $frames = @()
        Start-Sleep -Milliseconds 15
    }
    throw 'Could not obtain two fresh Full HD frames within 100 ms of each other.'
} finally {
    foreach ($frame in $frames) { if ($frame) { $frame.Dispose() } }
    foreach ($reader in $readers) {
        try { $null = Await-Operation ($reader.StopAsync()) } catch {}
        $reader.Dispose()
    }
    foreach ($capture in $captures) { $capture.Dispose() }
}
