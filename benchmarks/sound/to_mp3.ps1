# Encodes a WAV to MP3 with Windows' own encoder (Media Foundation through WinRT's MediaTranscoder), for test files
# on a machine without FFmpeg.  powershell -File benchmarks\sound\to_mp3.ps1 IN.wav OUT.mp3 [KBPS]
param([string]$In, [string]$Out, [int]$Kbps = 192)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Transcoding.MediaTranscoder, Windows.Media.Transcoding, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$asAction = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncActionWithProgress`1' } | Select-Object -First 1
function Wait-Op($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); $task.Result }
$src = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync((Resolve-Path $In).Path)) ([Windows.Storage.StorageFile])
$dir = Split-Path -Parent ([IO.Path]::GetFullPath($Out))
$folder = Wait-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($dir)) ([Windows.Storage.StorageFolder])
$dst = Wait-Op ($folder.CreateFileAsync((Split-Path -Leaf $Out), [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
$quality = if ($Kbps -ge 192) { 'High' } else { 'Medium' }
$profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp3([Windows.Media.MediaProperties.AudioEncodingQuality]::$quality)
$profile.Audio.Bitrate = [uint32]($Kbps * 1000)
$tc = New-Object Windows.Media.Transcoding.MediaTranscoder
$prep = Wait-Op ($tc.PrepareFileTranscodeAsync($src, $dst, $profile)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
if (-not $prep.CanTranscode) { throw "can't transcode: $($prep.FailureReason)" }
$task = $asAction.MakeGenericMethod([double]).Invoke($null, @($prep.TranscodeAsync()))
$task.Wait()
"$Out written"
