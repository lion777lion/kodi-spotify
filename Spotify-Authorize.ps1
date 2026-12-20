# Windows PowerShell 5.1 or PowerShell 7. Files are relative to this script.
$ErrorActionPreference = 'Stop'
$requestPath = Join-Path $PSScriptRoot 'spotify-request.json'
$responsePath = Join-Path $PSScriptRoot 'spotify-response.json'
$request = Get-Content -LiteralPath $requestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($request.state -cnotmatch '^[A-Za-z0-9_-]{43}$' -or
    $request.client_id -cnotmatch '^[A-Za-z0-9]{32}$' -or
    $request.code_challenge -cnotmatch '^[A-Za-z0-9_-]{43}$') {
    throw 'Invalid request. Create a fresh request in Lion Stream.'
}
$redirect = 'http://127.0.0.1:43821/callback'
$scope = 'user-library-read playlist-read-private playlist-read-collaborative user-follow-read user-read-recently-played'
$params = [ordered]@{
    client_id = $request.client_id
    response_type = 'code'
    redirect_uri = $redirect
    scope = $scope
    state = $request.state
    code_challenge_method = 'S256'
    code_challenge = $request.code_challenge
    show_dialog = 'true'
}
$query = ($params.GetEnumerator() | ForEach-Object {
    $_.Key + '=' + [Uri]::EscapeDataString([string]$_.Value)
}) -join '&'
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,43821)
$listener.ExclusiveAddressUse = $true
$done = $false
try {
    $listener.Start()
    Start-Process -FilePath ('https://accounts.spotify.com/authorize?' + $query)
    Write-Host 'Approve Spotify access in your browser. Waiting for the callback...'
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    while (!$done -and [DateTime]::UtcNow -lt $deadline) {
        if (!$listener.Pending()) { Start-Sleep -Milliseconds 120; continue }
        $peer = $listener.AcceptTcpClient()
        try {
            $peer.ReceiveTimeout = 2500
            $stream = $peer.GetStream()
            $reader = [IO.StreamReader]::new($stream,[Text.Encoding]::ASCII)
            $line = $reader.ReadLine()
            $validHost = $false
            for ($i=0; $i -lt 64; $i++) {
                $header = $reader.ReadLine()
                if (!$header) { break }
                if ($header -eq 'Host: 127.0.0.1:43821') { $validHost = $true }
            }
            if (!$validHost -or $line -cnotmatch '^GET /callback\?([^ ]+) HTTP/1\.[01]$') { continue }
            $fields = @{}
            foreach ($part in ($Matches[1] -split '&')) {
                $pair = $part -split '=',2
                if ($pair.Count -eq 2) {
                    $fields[$pair[0]] = [Net.WebUtility]::UrlDecode($pair[1])
                }
            }
            if ($fields.state -cne $request.state) { continue }
            if (!$fields.code) { throw 'Spotify did not grant access.' }
            $body = @{state=$request.state;code=$fields.code} | ConvertTo-Json -Compress
            [IO.File]::WriteAllText($responsePath,$body,[Text.UTF8Encoding]::new($false))
            $done = $true
            $page = "HTTP/1.1 200 OK`r`nContent-Type: text/plain`r`nCache-Control: no-store`r`nConnection: close`r`n`r`nCopy spotify-response.json to Downloads/LionStream on your Pi now. You can close this tab."
            $bytes = [Text.Encoding]::ASCII.GetBytes($page)
            $stream.Write($bytes,0,$bytes.Length)
        } catch [IO.IOException] {
            if ($_.Exception.Message -like '*WriteAllText*') { throw }
        } finally { $peer.Dispose() }
    }
} finally { $listener.Stop() }
if (!$done) { throw 'Sign-in timed out. Create a fresh request in Kodi.' }
Write-Host 'Copy spotify-response.json to Downloads/LionStream on your Pi now.'
