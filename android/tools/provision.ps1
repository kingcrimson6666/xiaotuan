[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidateSet('init','sign')][string]$Operation,
      [Parameter(Mandatory=$true)][string]$KeyDirectory,
      [string]$InputFile, [string]$OutputFile)
# Local Windows provisioning key. The APK contains only the matching public verification key.
$ErrorActionPreference = 'Stop'
$repo=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..')).TrimEnd('\')+'\'
$KeyDirectory=[IO.Path]::GetFullPath($KeyDirectory)
if (($KeyDirectory.TrimEnd('\')+'\').StartsWith($repo,[StringComparison]::OrdinalIgnoreCase)) {
    throw "Use a private key directory outside the repository"
}
$null=New-Item -ItemType Directory -Force -Path $KeyDirectory
$path=Join-Path $KeyDirectory "enroller-v1.dpapi"
$entropy=[Text.Encoding]::UTF8.GetBytes("dev.xiaotuan.enroll.v1")
$scope=[Security.Cryptography.DataProtectionScope]::CurrentUser
$algo=[Security.Cryptography.ECDsa]::Create([Security.Cryptography.ECCurve+NamedCurves]::nistP256)
try {
 if(Test-Path -LiteralPath $path){
   $raw=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($path),$entropy,$scope)
   $used=0
   $algo.ImportPkcs8PrivateKey($raw,[ref]$used)
   [Array]::Clear($raw,0,$raw.Length)
 } elseif($Operation -eq 'init'){
   $raw=$algo.ExportPkcs8PrivateKey()
   $wrapped=[Security.Cryptography.ProtectedData]::Protect($raw,$entropy,$scope)
   [IO.File]::WriteAllBytes($path,$wrapped)
   [Array]::Clear($raw,0,$raw.Length)
 }else{throw "Provisioning authority is missing"}
 $spki=[Convert]::ToBase64String($algo.ExportSubjectPublicKeyInfo())
 $pin=Join-Path $KeyDirectory "enroller.txt"
 if($Operation -eq 'init'){
   if((Test-Path -LiteralPath $pin) -and ([IO.File]::ReadAllText($pin).Trim() -ne $spki)){throw "Another organizer is already pinned"}
   $null=New-Item -ItemType Directory -Force -Path (Split-Path -Parent $pin)
   [IO.File]::WriteAllText($pin,$spki,[Text.Encoding]::ASCII)
   Write-Output "Provisioning public key ready"
 }else{
   if([IO.File]::ReadAllText($pin).Trim() -ne $spki){throw "Organizer key mismatch"}
   $bytes=[IO.File]::ReadAllBytes($InputFile)
   if($bytes.Length -gt 32000){throw "Invalid enrollment"}
   $config=[Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json
   if($config.type -ne 'xt-profile-v1' -or !$config.device -or !$config.certificate -or !$config.expires){throw "Not an enrollment response"}
   $sig=$algo.SignData($bytes,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.DSASignatureFormat]::Rfc3279DerSequence)
   $out=@{enrollment=[Convert]::ToBase64String($bytes);signature=[Convert]::ToBase64String($sig)} | ConvertTo-Json -Compress
   [IO.File]::WriteAllText($OutputFile,$out,[Text.Encoding]::ASCII)
   Write-Output "Enrollment profile signed"
 }
}finally{$algo.Dispose()}
