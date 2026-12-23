# Compiles the setup program with the compiler that is part of Windows:
#   powershell -ExecutionPolicy Bypass -File deploy/windows/setup/build.ps1 OUTPUT.exe
param([Parameter(Mandatory)][string]$Output)
$ErrorActionPreference = 'Stop'
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
Push-Location $PSScriptRoot
try {
    & "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /optimize+ /target:winexe /platform:anycpu `
        /win32icon:allmachine.ico /win32manifest:setup.manifest "/out:$Output" `
        /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Web.Extensions.dll `
        /r:System.Windows.Forms.dll /r:System.Drawing.dll Setup.cs
    if ($LASTEXITCODE -ne 0) { throw 'The setup program could not be compiled.' }
} finally { Pop-Location }
