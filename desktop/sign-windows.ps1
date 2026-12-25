# Signs one file with Azure Artifact Signing. The Tauri command line calls it for the app, the
# uninstaller and the installer. The service reads AZURE_TENANT_ID, AZURE_CLIENT_ID and
# AZURE_CLIENT_SECRET from the environment.
param([Parameter(Mandatory)][string]$File)
$ErrorActionPreference = "Stop"
Invoke-ArtifactSigning -Endpoint $env:AZURE_SIGNING_ENDPOINT `
  -CodeSigningAccountName $env:AZURE_SIGNING_ACCOUNT -CertificateProfileName $env:AZURE_SIGNING_PROFILE `
  -Files (Resolve-Path $File).Path -FileDigest SHA256 `
  -TimestampRfc3161 "http://timestamp.acs.microsoft.com" -TimestampDigest SHA256
if ((Get-AuthenticodeSignature $File).Status -ne "Valid") { throw "the file was not signed" }
