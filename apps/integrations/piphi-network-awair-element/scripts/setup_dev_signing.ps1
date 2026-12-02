# Test-only, current-user Authenticode setup. Never exports a private key.
[CmdletBinding()]
param(
    [switch]$TrustForCurrentUser
)

$ErrorActionPreference = 'Stop'
$appRoot = Split-Path $PSScriptRoot -Parent
$state = Join-Path $env:LOCALAPPDATA 'PiPhi\dev-signing\awair-element'
$recordPath = Join-Path $state 'certificate.json'
New-Item -ItemType Directory -Path $state -Force | Out-Null

if (Test-Path $recordPath) {
    $record = Get-Content $recordPath -Raw | ConvertFrom-Json
    $certificate = Get-Item "Cert:\CurrentUser\My\$($record.thumbprint)"
    if (-not $certificate.HasPrivateKey -or $certificate.NotAfter -le (Get-Date)) {
        throw 'Existing development certificate has no usable private key or has expired.'
    }
    if ($certificate.GetNameInfo('SimpleName', $false) -ne $record.identity) {
        throw 'Recorded identity does not match the development certificate.'
    }
} else {
    $identity = 'PiPhi Awair Development - ' + ([guid]::NewGuid().ToString('N').Substring(0, 12))
    $certificate = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject "CN=$identity" `
        -FriendlyName 'PiPhi Awair TEST ONLY (90 days)' `
        -CertStoreLocation 'Cert:\CurrentUser\My' `
        -KeyAlgorithm RSA `
        -KeyLength 3072 `
        -HashAlgorithm SHA256 `
        -KeyExportPolicy NonExportable `
        -NotAfter (Get-Date).AddDays(90)
    $record = [ordered]@{
        identity = $identity
        thumbprint = $certificate.Thumbprint
        expires = $certificate.NotAfter.ToUniversalTime().ToString('o')
        scope = 'current-user-test-only'
    }
    $record | ConvertTo-Json | Set-Content $recordPath -Encoding UTF8
}

$publicCertificate = Join-Path $state 'awair-development.cer'
Export-Certificate -Cert $certificate -FilePath $publicCertificate -Force | Out-Null
if ($TrustForCurrentUser) {
    # Both stores are scoped to this user, never LocalMachine.
    foreach ($store in @('Root', 'TrustedPublisher')) {
        if (-not (Test-Path "Cert:\CurrentUser\$store\$($certificate.Thumbprint)")) {
            Import-Certificate -FilePath $publicCertificate `
                -CertStoreLocation "Cert:\CurrentUser\$store" | Out-Null
        }
    }
}

# This is a proposed Chief policy file, NOT enabled in any running service.
$policyPath = Join-Path $state 'chief-test-trust-policy.json'
$config = Get-Content (Join-Path $appRoot 'native-bundle.windows-amd64.example.json') -Raw |
    ConvertFrom-Json
$config.signing.identity = $record.identity
$dist = Join-Path $appRoot 'dist'
New-Item -ItemType Directory -Path $dist -Force | Out-Null
$configPath = Join-Path $dist 'native-bundle.windows-amd64.dev.json'
# Node's JSON parser does not accept PowerShell 5.1's UTF-8 BOM.
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 10), $utf8)
[IO.File]::WriteAllText(
    $policyPath,
    (@{identities = @{authenticode = @($record.identity)}} | ConvertTo-Json -Depth 4),
    $utf8
)

Write-Output "TEST ONLY signing identity: $($record.identity)"
Write-Output "Certificate thumbprint: $($certificate.Thumbprint)"
Write-Output "Public certificate: $publicCertificate"
Write-Output "Authoring config: $configPath"
Write-Output "Chief test policy (not activated): $policyPath"
Write-Output 'Private key remains non-exportable in the current-user Windows certificate store.'
