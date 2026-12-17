param(
    [Parameter(Mandatory=$true)][string]$FirstId,
    [Parameter(Mandatory=$true)][string]$SecondId,
    [string]$Directory,
    [ValidateSet('Capture','Status','Lower','Replay')][string]$Operation = 'Capture',
    [ValidateRange(1,4)][int]$Stops = 1,
    [switch]$UseBaseline,
    [double]$FirstExposure,
    [double]$SecondExposure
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
    if ([Threading.Tasks.Task]::WaitAny([Threading.Tasks.Task[]]@($task),8000) -lt 0) {
        throw 'Timed out waiting for the external camera.'
    }
    return $task.GetAwaiter().GetResult()
}
function RelativeSeconds { return [Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency }
function Write-CameraImage($frame, $path) {
    if ($frame.Format.Subtype -eq 'MJPG' -and $frame.BufferMediaFrame.Buffer) {
        [IO.File]::WriteAllBytes($path, [CameraJpeg]::Copy($frame.BufferMediaFrame.Buffer))
        return
    }
    $bitmap = $frame.VideoMediaFrame.SoftwareBitmap
    if (!$bitmap -or $bitmap.PixelWidth -ne 1920 -or $bitmap.PixelHeight -ne 1080) {
        throw 'Expected a Full HD software bitmap or MJPEG buffer.'
    }
    $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]::new()
    $converted = $null
    try {
        $encoderType = [Windows.Graphics.Imaging.BitmapEncoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
        $encoder = Await-Operation ($encoderType::CreateAsync($encoderType::JpegEncoderId,$stream)) $encoderType
        if ($bitmap.BitmapPixelFormat -ne 'Bgra8') {
            $converted = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]::Convert(
                $bitmap,[Windows.Graphics.Imaging.BitmapPixelFormat,Windows.Graphics.Imaging,ContentType=WindowsRuntime]::Bgra8)
            $bitmap = $converted
        }
        $encoder.SetSoftwareBitmap($bitmap)
        $null = Await-Operation ($encoder.FlushAsync())
        $stream.Seek(0)
        $inputStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
        try {
            $outputStream = [IO.File]::Create($path)
            try { $inputStream.CopyTo($outputStream) } finally { $outputStream.Dispose() }
        } finally { $inputStream.Dispose() }
    } finally {
        if ($converted) { $converted.Dispose() }
        $stream.Dispose()
    }
}
function Read-Exposure($control, $id) {
    $caps = $control.Capabilities
    if (!$caps.Supported) { return @{id=$id; supported=$false} }
    [double]$value = 0
    [bool]$automatic = $false
    if (!$control.TryGetValue([ref]$value) -or
        ($caps.AutoModeSupported -and !$control.TryGetAuto([ref]$automatic))) {
        throw "Unable to read the exposure of camera $id"
    }
    return @{id=$id; supported=$true; value_log2_s=$value; auto=$automatic;
             auto_supported=$caps.AutoModeSupported; min_log2_s=$caps.Min;
             max_log2_s=$caps.Max; step_log2_s=$caps.Step}
}
function Set-ManualExposure($control, $id, [double]$value) {
    $current = Read-Exposure $control $id
    if ($current.auto -and !$control.TrySetAuto($false)) { throw "Camera $id refused manual exposure" }
    if (!$control.TrySetValue($value)) { throw "Camera $id refused exposure $value" }
    $readback = Read-Exposure $control $id
    if ($readback.auto -or [Math]::Abs($readback.value_log2_s - $value) -gt 0.0001) {
        throw "Camera $id did not verify the requested manual exposure"
    }
    return $readback
}
function Open-AssignedCamera($id,$exclusive) {
    if ($id -notlike 'USB\VID_09DA&PID_2695&MI_00\*') { throw 'Expected a commissioned A4tech PnP camera ID.' }
    $interfacePrefix = '\\?\' + $id.Replace('\', '#') + '#{'
    $assigned = @($all | Where-Object { $_.Name -eq 'A4tech FHD 1080P PC Camera' -and $_.Id.StartsWith($interfacePrefix, [StringComparison]::OrdinalIgnoreCase) })
    if ($assigned.Count -ne 1) { throw "Assigned A4tech camera unavailable: $id" }
    $settings = New-Object Windows.Media.Capture.MediaCaptureInitializationSettings
    $settings.VideoDeviceId = $assigned[0].Id
    $settings.StreamingCaptureMode = [Windows.Media.Capture.StreamingCaptureMode]::Video
    $settings.MemoryPreference = [Windows.Media.Capture.MediaCaptureMemoryPreference,Windows.Media.Capture,ContentType=WindowsRuntime]::Cpu
    $settings.SharingMode = if ($exclusive) { [Windows.Media.Capture.MediaCaptureSharingMode]::ExclusiveControl }
                            else { [Windows.Media.Capture.MediaCaptureSharingMode]::SharedReadOnly }
    $capture = New-Object Windows.Media.Capture.MediaCapture
    try { $null = Await-Operation ($capture.InitializeAsync($settings)) } catch { $capture.Dispose(); throw }
    return $capture
}
function Start-SharedReader($capture,$id) {
    $sources = @($capture.FrameSources | ForEach-Object { $_.Value } | Where-Object {
        $_.Info.SourceKind -eq 'Color' -and $_.CurrentFormat.Subtype -eq 'MJPG' -and
        $_.CurrentFormat.VideoFormat.Width -eq 1920 -and $_.CurrentFormat.VideoFormat.Height -eq 1080
    })
    foreach ($source in $sources) {
        $reader = Await-Operation ($capture.CreateFrameReaderAsync($source)) ([Windows.Media.Capture.Frames.MediaFrameReader])
        try {
            if ((Await-Operation ($reader.StartAsync()) ([Windows.Media.Capture.Frames.MediaFrameReaderStartStatus])) -eq 'Success') {
                return $reader
            }
        } catch { $reader.Dispose(); throw }
        $reader.Dispose()
    }
    throw "Camera ${id} has no shared Full HD MJPEG reader."
}
function Confirm-Exposure($capture,$id,$target) {
    $observed = Read-Exposure $capture.VideoDeviceController.Exposure $id
    if (!$observed.supported -or $observed.auto -or [math]::Abs($observed.value_log2_s - $target) -gt 0.0001) {
        throw "Shared camera ${id} reported exposure $($observed.value_log2_s) auto=$($observed.auto); expected manual $target."
    }
}
$captures = @()
$readers = @()
$frames = @($null,$null)
$ids = @($FirstId,$SecondId)
$controls = @()
$before = @()
$changed = @()
$result = @{}
$success = $false
$writing = $Operation -in 'Lower','Replay'
try {
    if ($Operation -in 'Capture','Replay' -and !$Directory) { throw 'An image directory is required.' }
    if ($FirstId -eq $SecondId) { throw 'Two distinct external camera IDs are required.' }
    $all = Await-Operation ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync([Windows.Devices.Enumeration.DeviceClass]::VideoCapture)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
    foreach ($id in @($FirstId, $SecondId)) {
        $capture = Open-AssignedCamera $id $writing
        $captures += $capture
        if ($Operation -ne 'Capture') {
            $control = $capture.VideoDeviceController.Exposure
            $controls += $control
            $before += Read-Exposure $control $id
        }
    }
    if ($Operation -eq 'Status') {
        @{cameras=$before} | ConvertTo-Json -Depth 4 -Compress
        return
    }
    if ($writing) {
        $requested = @($FirstExposure,$SecondExposure)
        $targets = @{}
        for ($i=0; $i -lt 2; $i++) {
            $old = $before[$i]
            if (!$old.supported -or $old.step_log2_s -le 0) { throw "Adjustable exposure unavailable on camera $($ids[$i])" }
            $value = $requested[$i]
            if ($Operation -eq 'Lower' -and !$UseBaseline) { $value = $old.value_log2_s }
            $index = ($value - $old.min_log2_s) / $old.step_log2_s
            if ([double]::IsNaN($value) -or [double]::IsInfinity($value) -or
                $value -lt $old.min_log2_s -or $value -gt $old.max_log2_s -or
                [Math]::Abs($index - [Math]::Round($index)) -gt 0.0001) {
                throw "Exposure outside the supported range or step on camera $($ids[$i])"
            }
            if ($Operation -eq 'Lower') {
                $stepsFromMin = [Math]::Floor(($value - $Stops - $old.min_log2_s) / $old.step_log2_s + 0.000001)
                $next = $old.min_log2_s + [Math]::Max(0.0,$stepsFromMin) * $old.step_log2_s
                if ($next -ge $value) { throw "Camera $($ids[$i]) is already at minimum exposure" }
                $value = $next
            }
            $targets[$ids[$i]] = $value
        }
        $result.cameras = @()
        for ($i=0; $i -lt 2; $i++) {
            $old = $before[$i]
            $value = $targets[$ids[$i]]
            $current = $old.Clone()
            if ($old.auto -or $old.value_log2_s -ne $value) {
                $changed += $i
                $current = Set-ManualExposure $controls[$i] $ids[$i] $value
            }
            $current.previous_log2_s = $old.value_log2_s
            $current.previous_auto = $old.auto
            $current.target_log2_s = $value
            $result.cameras += $current
        }
        $result.exposure_targets = $targets
        if (!$Directory) {
            $success = $true
            $result | ConvertTo-Json -Depth 4 -Compress
            return
        }
        # These UVC cameras expose controls to an exclusive session, but supply
        # timestamped frames through the Windows shared frame server.
        foreach ($capture in $captures) { $capture.Dispose() }
        $captures = @()
        $reopenForRollback = $true
        foreach ($id in $ids) { $captures += Open-AssignedCamera $id $false }
    }
    for ($i=0; $i -lt 2; $i++) {
        $readers += Start-SharedReader $captures[$i] $ids[$i]
        if ($writing) { Confirm-Exposure $captures[$i] $ids[$i] $targets[$ids[$i]] }
    }
    if ($writing) { Start-Sleep -Milliseconds 450 }
    $start = RelativeSeconds
    $deadline = $start + 5.0
    $seen = @('no frames','no frames')
    $bestSkew = [double]::PositiveInfinity
    while ((RelativeSeconds) -lt $deadline) {
        for ($i=0; $i -lt 2; $i++) {
            $sample = $readers[$i].TryAcquireLatestFrame()
            if (!$sample) { continue }
            $buffer = [bool]$sample.BufferMediaFrame.Buffer
            $bitmap = [bool]$sample.VideoMediaFrame.SoftwareBitmap
            $seen[$i] = "$($sample.Format.Subtype) buffer=$buffer bitmap=$bitmap stamp=$($sample.SystemRelativeTime)"
            if ($null -ne $sample.SystemRelativeTime -and ($bitmap -or ($buffer -and $sample.Format.Subtype -eq 'MJPG'))) {
                if ($frames[$i]) { $frames[$i].Dispose() }
                $frames[$i] = $sample
            } else { $sample.Dispose() }
        }
        if ($frames[0] -and $frames[1]) {
            $ticks = @($frames[0].SystemRelativeTime.Ticks, $frames[1].SystemRelativeTime.Ticks)
            $t0 = $ticks[0] / 1e7
            $t1 = $ticks[1] / 1e7
            $read = RelativeSeconds
            $bestSkew = [Math]::Min($bestSkew,[Math]::Abs($t1 - $t0))
            if ([Math]::Min($t0,$t1) -ge $start -and [Math]::Abs($t1 - $t0) -le 0.10 -and
                [Math]::Max($t0,$t1) -le $read + 0.02 -and $read - [Math]::Min($t0,$t1) -lt 0.5) {
                $offset = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0 - $read
                for ($i=0; $i -lt 2; $i++) {
                    if ($writing) { Confirm-Exposure $captures[$i] $ids[$i] $targets[$ids[$i]] }
                    Write-CameraImage $frames[$i] (Join-Path $Directory ('camera-{0}.jpg' -f ($i+1)))
                }
                $result.frame_times = @(($t0 + $offset),($t1 + $offset))
                $result.system_relative_ticks_100ns = $ticks
                $success = $true
                $result | ConvertTo-Json -Depth 4 -Compress
                return
            }
        }
        Start-Sleep -Milliseconds 15
    }
    throw "No fresh Full HD pair within 100 ms; best skew $bestSkew s, clock $start; sources: $($seen -join ' / ')"
} finally {
    $rollbackErrors = @()
    foreach ($frame in $frames) { if ($frame) { $frame.Dispose() } }
    foreach ($reader in $readers) {
        try { $null = Await-Operation ($reader.StopAsync()) } catch {}
        $reader.Dispose()
    }
    if ($reopenForRollback -and !$success) {
        foreach ($capture in $captures) { $capture.Dispose() }
        $captures = @()
    }
    if (!$success) {
        foreach ($i in $changed) {
            try {
                if ($reopenForRollback) {
                    $rollbackCapture = Open-AssignedCamera $ids[$i] $true
                    $captures += $rollbackCapture
                    $controls[$i] = $rollbackCapture.VideoDeviceController.Exposure
                }
                $original = $before[$i]
                if ($original.auto) {
                    try { $null = Set-ManualExposure $controls[$i] $ids[$i] $original.value_log2_s } finally {
                        if (!$controls[$i].TrySetAuto($true) -or !(Read-Exposure $controls[$i] $ids[$i]).auto) {
                            throw 'Camera did not restore auto-exposure.'
                        }
                    }
                } else {
                    $null = Set-ManualExposure $controls[$i] $ids[$i] $original.value_log2_s
                }
            } catch { $rollbackErrors += "$($ids[$i]): $($_.Exception.Message)" }
        }
    }
    foreach ($capture in $captures) { $capture.Dispose() }
    if ($rollbackErrors) { throw ("Could not restore camera exposure: " + ($rollbackErrors -join ', ')) }
}
