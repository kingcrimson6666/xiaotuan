param([Parameter(Mandatory)][string]$OutputFile)
$ErrorActionPreference='Stop'
if(Test-Path -LiteralPath $OutputFile){throw 'Choose a new output file'}
$net=Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319'
$src=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'BindOwner.cs') -Encoding utf8 -Raw
$temp=Join-Path $env:TEMP ('xt-bind-'+[guid]::NewGuid()+'.cs')
try{
    [IO.File]::WriteAllText($temp,$src,[Text.UTF8Encoding]::new($true))
    $refs=@('WindowsBase','PresentationCore','PresentationFramework')|ForEach-Object {'/reference:'+(Join-Path $net "WPF\$_.dll")}
    & (Join-Path $net 'csc.exe') /nologo /optimize+ /target:winexe /platform:x64 /reference:System.Web.Extensions.dll /reference:System.Drawing.dll /reference:System.Xaml.dll @refs "/out:$OutputFile" $temp
    if($LASTEXITCODE -ne 0){throw 'Binding app failed to compile'}
}finally{
    if(Test-Path -LiteralPath $temp){Remove-Item -LiteralPath $temp}
}
