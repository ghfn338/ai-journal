$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Net.Http, System.IO.Compression, System.IO.Compression.FileSystem

function Send-Progress($stage, [long]$bytes) {
    [Console]::WriteLine((@{ stage = $stage; bytes = $bytes } | ConvertTo-Json -Compress))
}

function Receive-Archive($job, $destination) {
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $handler.UseCookies = $false
    $client = [System.Net.Http.HttpClient]::new($handler)
    $limit = [Threading.CancellationTokenSource]::new(300000)
    try {
        $response = $client.GetAsync($job.url, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead,
                                     $limit.Token).GetAwaiter().GetResult()
        try {
            if ([int]$response.StatusCode -eq 407) { throw 'setup_proxy' }
            if ([int]$response.StatusCode -ne 200) { throw 'setup_network' }
            $declared = $response.Content.Headers.ContentLength
            if ($null -ne $declared -and $declared -ne $job.bytes) { throw 'setup_integrity' }
            $stream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
            $output = [IO.File]::Open($destination, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
            try {
                $buffer = [byte[]]::new(65536)
                [long]$received = 0
                [long]$reported = -1MB
                while (($length = $stream.ReadAsync($buffer, 0, $buffer.Length, $limit.Token).GetAwaiter().GetResult()) -gt 0) {
                    $received += $length
                    if ($received -gt $job.bytes) { throw 'setup_integrity' }
                    $output.Write($buffer, 0, $length)
                    if ($received - $reported -ge 1MB) {
                        Send-Progress 'download' $received
                        $reported = $received
                    }
                }
                if ($received -ne $job.bytes) { throw 'setup_integrity' }
            } finally {
                $output.Dispose()
                $stream.Dispose()
            }
        } finally {
            $response.Dispose()
        }
    } catch {
        if ($limit.IsCancellationRequested) { throw 'setup_timeout' }
        throw
    } finally {
        $client.Dispose()
        $limit.Dispose()
    }
}

function Expand-Runtime($job, $archive, $output) {
    # Only the Python ZIP's flat files and the two named Node.js files become local files.
    $zip = [IO.Compression.ZipFile]::OpenRead($archive)
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    try {
        if ($zip.Entries.Count -gt 12000) { throw 'setup_archive' }
        $entries = if ($job.kind -eq 'python') { $zip.Entries } else {
            $zip.Entries | Where-Object { $_.FullName -ceq ($job.base + '/node.exe') -or
                                         $_.FullName -ceq ($job.base + '/LICENSE') }
        }
        [long]$total = 0
        $budget = if ($job.kind -eq 'python') { 64MB } else { 128MB }
        foreach ($entry in $entries) {
            $name = if ($job.kind -eq 'python') { $entry.FullName } else { $entry.Name }
            if ($name -notmatch '^(?!\.{1,2}$)(?!.*\.$)(?!(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$))[a-z0-9_.-]{1,80}$' -or
                -not $seen.Add($name) -or $seen.Count -gt 89 -or $name -ieq 'ready.json') { throw 'setup_archive' }
            $attributes = $entry.ExternalAttributes
            $mode = ($attributes -shr 16) -band 0xF000
            if (($mode -ne 0 -and $mode -ne 0x8000) -or ($attributes -band 0x410) -ne 0) { throw 'setup_archive' }
            if ($entry.Length -gt $budget - $total) { throw 'setup_archive' }
            $source = $entry.Open()
            $destination = $null
            try {
                $destination = [IO.File]::Open([IO.Path]::Combine($output, $name), [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
                $buffer = [byte[]]::new(65536)
                [long]$written = 0
                while (($length = $source.Read($buffer, 0, $buffer.Length)) -gt 0) {
                    $written += $length
                    $total += $length
                    if ($written -gt $entry.Length -or $total -gt $budget) { throw 'setup_archive' }
                    $destination.Write($buffer, 0, $length)
                }
                if ($written -ne $entry.Length) { throw 'setup_archive' }
            } finally {
                if ($null -ne $destination) { $destination.Dispose() }
                $source.Dispose()
            }
        }
        if ($job.kind -eq 'node' -and ($seen.Count -ne 2 -or -not $seen.Contains('node.exe') -or -not $seen.Contains('LICENSE'))) {
            throw 'setup_archive'
        }
        if ($job.kind -eq 'python' -and (-not $seen.Contains('python.exe') -or -not $seen.Contains('LICENSE.txt'))) {
            throw 'setup_archive'
        }
    } finally {
        $zip.Dispose()
    }
}

function Start-Setup {
    $stage = 'setup_unavailable'
    try {
        $job = [Console]::ReadLine() | ConvertFrom-Json
        if ($job.arch -notin @('x64', 'arm64') -or $job.kind -notin @('python', 'node') -or
            $job.version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or
            $job.sha256 -notmatch '^[a-f0-9]{64}$' -or $job.bytes -lt 1MB -or $job.bytes -gt 64MB) {
            throw 'setup_archive'
        }
        if ($job.kind -eq 'python') {
            $suffix = if ($job.arch -eq 'x64') { 'amd64' } else { 'arm64' }
            $url = 'https://www.python.org/ftp/python/' + $job.version + '/python-' + $job.version + '-embed-' + $suffix + '.zip'
        } else {
            $base = 'node-v' + $job.version + '-win-' + $job.arch
            if ($job.base -cne $base) { throw 'setup_archive' }
            $url = 'https://nodejs.org/download/release/v' + $job.version + '/' + $base + '.zip'
        }
        if ($job.url -cne $url) { throw 'setup_archive' }
        $root = (Get-Location).ProviderPath
        if ((Get-Item -LiteralPath $root -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'setup_path' }
        $archive = [IO.Path]::Combine($root, 'runtime.zip.part')
        $target = [IO.Path]::Combine($root, 'files')
        $stage = 'setup_network'
        Send-Progress 'download' 0
        Receive-Archive $job $archive
        $stage = 'setup_integrity'
        Send-Progress 'verify' $job.bytes
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ine $job.sha256) { throw 'setup_integrity' }
        $stage = 'setup_archive'
        Send-Progress 'extract' $job.bytes
        New-Item -ItemType Directory -Path $target -ErrorAction Stop | Out-Null
        Expand-Runtime $job $archive $target
        [Console]::WriteLine('{"done":true}')
    } catch {
        $exception = $_.Exception
        $code = $exception.Message
        while ($null -ne $exception) {
            if (($exception.HResult -band 0xFFFF) -in @(0x27, 0x70)) { $code = 'setup_space'; break }
            $exception = $exception.InnerException
        }
        if ($code -notin @('setup_network', 'setup_timeout', 'setup_proxy', 'setup_integrity', 'setup_archive', 'setup_path', 'setup_space')) {
            $code = $stage
        }
        [Console]::WriteLine((@{ error = $code } | ConvertTo-Json -Compress))
        exit 1
    }
}

Start-Setup
