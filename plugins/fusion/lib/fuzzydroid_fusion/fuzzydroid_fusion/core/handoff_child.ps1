# The handed-off half of core.handoff, run in the signed-in user's session.
#
# core.handoff writes this script, with the command's arguments filled in,
# into a call folder it owns, beside child.py and two empty files it made:
# started.json and result.json. A one-off task runs it as the user, through
# Windows PowerShell 5.1, which every Windows 10 and 11 has, in a console
# with no window:
#
#   conhost.exe --headless powershell.exe -NoProfile -NonInteractive
#       -ExecutionPolicy Bypass -EncodedCommand <run child.ps1 by its literal path>
#
# As the user, it finds their own install of the plugin: the venv that
# venv_path names in their state file, %APPDATA%\fuzzydroid\fusion.toml. It
# runs child.py with that venv's Python, which runs fzd-fusion there and
# prints its result as one line of JSON. It writes {pid} into started.json
# first, then into result.json:
#
#   {venv, failure, detail, python_exit, record, stderr}
#
# `failure` is "no_install" (no state file, no venv_path, or no Python in
# that venv: `detail` says which), "stopped" (the task was ended first, and
# this script stopped the command), "child" (this script failed: `detail`),
# or null; `record` is child.py's line. The user may only write the data of
# those two files: each is truncated and written in place, never replaced.
#
# The Python runs in a job object of this script's: ending the job ends it,
# and the processes it runs in the job (the interpreter a venv's python.exe
# starts lives in a job of that launcher's, which ends with it). Processes
# the command starts, Fusion among them, leave the job as they start, so
# ending it never ends them. Task Scheduler ends a task by ending its
# console, not this script: this script watches the process that started
# it, and once that is gone, ends the job. Should this script itself be
# ended, Windows ends the job with it.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

# The fzd-fusion arguments, filled in by core.handoff (each a plain word).
$Arguments = @(ARGUMENTS)

$Here = $PSScriptRoot
$StderrTail = 4000

Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public sealed class FzdHandoffJob : IDisposable {
    const int ExtendedLimitInformation = 9;
    const uint KillOnJobClose = 0x2000, SilentBreakawayOk = 0x1000;

    [StructLayout(LayoutKind.Sequential)]
    struct Basic {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Extended {
        public Basic BasicLimits;
        public ulong ReadOperations, WriteOperations, OtherOperations;
        public ulong ReadTransfer, WriteTransfer, OtherTransfer;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct BasicProcessInformation {
        public IntPtr ExitStatus, PebBaseAddress, AffinityMask, BasePriority, UniqueProcessId;
        public IntPtr InheritedFromUniqueProcessId;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref Extended info, int size);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateJobObject(IntPtr job, uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();
    [DllImport("ntdll.dll")]
    static extern int NtQueryInformationProcess(IntPtr process, int infoClass,
        ref BasicProcessInformation info, int size, out int written);

    IntPtr handle;

    // A job that ends its processes once closed, and lets each process they
    // start leave it.
    public FzdHandoffJob() {
        handle = CreateJobObjectW(IntPtr.Zero, null);
        if (handle == IntPtr.Zero) throw new Win32Exception();
        Extended info = new Extended();
        info.BasicLimits.LimitFlags = KillOnJobClose | SilentBreakawayOk;
        if (!SetInformationJobObject(handle, ExtendedLimitInformation, ref info,
                                     Marshal.SizeOf(typeof(Extended)))) {
            int error = Marshal.GetLastWin32Error();
            CloseHandle(handle);
            throw new Win32Exception(error);
        }
    }

    public void Add(IntPtr process) {
        if (!AssignProcessToJobObject(handle, process)) throw new Win32Exception();
    }

    public void End() {
        if (!TerminateJobObject(handle, 1)) throw new Win32Exception();
    }

    public void Dispose() {
        if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; }
    }

    // The id of the process that started this one.
    public static int StarterId() {
        BasicProcessInformation info = new BasicProcessInformation();
        int written;
        int status = NtQueryInformationProcess(GetCurrentProcess(), 0, ref info,
                                               Marshal.SizeOf(typeof(BasicProcessInformation)),
                                               out written);
        if (status != 0) throw new Win32Exception("NtQueryInformationProcess: " + status);
        return (int)info.InheritedFromUniqueProcessId;
    }
}
'@

function Write-InPlace([string]$Name, $Data) {
    $json = ConvertTo-Json -InputObject $Data -Compress -Depth 3
    $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($json)
    $rights = [System.Security.AccessControl.FileSystemRights]'WriteData, AppendData, Synchronize'
    $share = [System.IO.FileShare]'ReadWrite, Delete'
    $file = New-Object System.IO.FileStream -ArgumentList @(
        (Join-Path $Here $Name), [System.IO.FileMode]::Open, $rights, $share, 4096,
        [System.IO.FileOptions]::None)
    try {
        $file.SetLength(0)
        $file.Write($bytes, 0, $bytes.Length)
    } finally {
        $file.Dispose()
    }
}

function Quote([string]$Text) {
    # One argument as Windows programs split a command line.
    if ($Text.Contains('"')) { throw "an argument holds a double quote: $Text" }
    return '"' + ($Text -replace '(\\+)$', '$1$1') + '"'
}

function Get-Starter {
    # The process that started this script (the task's console), or $null if
    # it is gone: a process of that id started after this one is another.
    try {
        $starter = [System.Diagnostics.Process]::GetProcessById([FzdHandoffJob]::StarterId())
        $me = [System.Diagnostics.Process]::GetCurrentProcess()
        if ($starter.HasExited -or $starter.StartTime -gt $me.StartTime) { return $null }
        return $starter
    } catch [System.ArgumentException] {
        return $null
    }
}

function Find-Python($Result) {
    $appdata = $env:APPDATA
    if (-not $appdata) { $appdata = [Environment]::GetFolderPath('ApplicationData') }
    $state = Join-Path $appdata 'fuzzydroid\fusion.toml'
    if (-not (Test-Path -LiteralPath $state -PathType Leaf)) {
        $Result.failure = 'no_install'
        $Result.detail = "there is no $state"
        return $null
    }
    $text = [System.IO.File]::ReadAllText($state)
    # venv_path as the plugin's setup writes it: a basic string, each backslash doubled.
    $found = [regex]::Match($text, '(?m)^[ \t]*venv_path[ \t]*=[ \t]*"((?:[^"\\\r\n]|\\\\)*)"[ \t]*\r?$')
    if (-not $found.Success) {
        $Result.failure = 'no_install'
        $Result.detail = "$state names no venv_path"
        return $null
    }
    $venv = $found.Groups[1].Value.Replace('\\', '\')
    $Result.venv = $venv
    if ($venv -notmatch '^[A-Za-z]:\\') {
        $Result.failure = 'no_install'
        $Result.detail = "the venv_path in $state, $venv, is not a folder on a drive of this computer"
        return $null
    }
    $python = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $Result.failure = 'no_install'
        $Result.detail = "its Python environment, $venv, is missing (the state file is $state)"
        return $null
    }
    return $python
}

$result = [ordered]@{ venv = $null; failure = $null; detail = $null; python_exit = $null;
                      record = $null; stderr = $null }
$job = $null
try {
    Write-InPlace 'started.json' @{ pid = $PID }
    $starter = Get-Starter
    $python = Find-Python $result
    if ($python -and -not $starter) {
        $result.failure = 'stopped'
        $result.detail = 'the task was ended before the command started'
    } elseif ($python) {
        $job = New-Object FzdHandoffJob
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = $python
        $start.Arguments = ((@('-I', (Join-Path $Here 'child.py')) + $Arguments) |
                            ForEach-Object { Quote $_ }) -join ' '
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        if ($env:USERPROFILE) { $start.WorkingDirectory = $env:USERPROFILE }
        $process = [System.Diagnostics.Process]::Start($start)
        try {
            $job.Add($process.Handle)
        } catch {
            if (-not $process.HasExited) { $process.Kill() }
            throw
        }
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        while (-not $process.WaitForExit(250)) {
            if ($starter.HasExited) {
                $job.End()
                [void]$process.WaitForExit(5000)
                $result.failure = 'stopped'
                $result.detail = 'the task was ended, so this script stopped the command'
                break
            }
        }
        if (-not $result.failure) {
            $result.python_exit = $process.ExitCode
            # A process the command started could hold the pipes open: wait for them only a while.
            if ($out.Wait(10000)) {
                $lines = @($out.Result -split "`r?`n" | Where-Object { $_ })
                if ($lines.Count) { $result.record = $lines[-1] }
            }
            if ($err.Wait(1000)) {
                $text = $err.Result
                if ($text.Length -gt $StderrTail) { $text = $text.Substring($text.Length - $StderrTail) }
                $result.stderr = $text
            }
        }
    }
} catch {
    $result.failure = 'child'
    $result.detail = ($_ | Out-String).Trim()
}
try {
    Write-InPlace 'result.json' $result
} finally {
    if ($job) { $job.Dispose() }
}
