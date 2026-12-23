$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "..\..\..\..\scripts\build_release.ps1")

Describe "Release version validation" {
    It "accepts four-part releases and prerelease or hotfix suffixes" {
        @("v0.5.2", "v0.5.2-hotfix", "v0.5.2-hotfix.1", "v0.5.2.2", "v0.5.2.2-alpha.1", "v0.5.2.2-beta.1", "v0.5.2.2-rc.1") |
            ForEach-Object { (Test-ReleaseVersion -Value $_) | Should Be $true }
    }

    It "rejects unsupported suffixes" {
        { Assert-ReleaseVersion -Value "v0.5.2-preview" } | Should Throw
    }
}

Describe "Release history" {
    It "writes only the 20 most recent published stable bodies, newest first" {
        $ReleaseHistoryPath = Join-Path $TestDrive "history.json"
        $ManifestPath = Join-Path $TestDrive "manifest.json"
        $Script:ReleaseVersion = "v1.0.21"
        1..23 | ForEach-Object {
            [ordered]@{
                tag_name = "v1.0.$_"
                draft = $_ -eq 23
                prerelease = $_ -eq 22
                published_at = [datetime]::new(2026, 1, $_)
                body = "# Feature`n- 新功能 $_"
            }
        } | ConvertTo-Json | Set-Content -LiteralPath $ReleaseHistoryPath -Encoding utf8
        Write-ReleaseManifest -Variants @() -Deltas @()
        $manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding utf8 | ConvertFrom-Json
        $manifest.release_notes.Count | Should Be 20
        $manifest.release_notes[0].version | Should Be "v1.0.21"
        $manifest.release_notes[0].body | Should Be "# Feature`n- 新功能 21"
        $manifest.release_notes[-1].version | Should Be "v1.0.2"
        $manifest.app.version | Should Be "v1.0.21"
    }
}

Describe "Build-DeltaPackage" {
    It "returns only one delta object after invoking 7z" {
        $fixtureRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("vsummary-delta-" + [guid]::NewGuid().ToString("N"))
        $previousRoot = Join-Path $fixtureRoot "previous"
        $currentRoot = Join-Path $fixtureRoot "current"
        $previousArchive = Join-Path $fixtureRoot "previous.7z"
        $fullArchive = Join-Path $fixtureRoot "vsummary-full-cpu-v2.7z"
        $originalBuildRoot = $BuildRootPath
        $originalOutputRoot = $OutputRootPath
        $originalReleaseVersion = $Script:ReleaseVersion
        $originalManifestPath = $ManifestPath

        try {
            New-Item -ItemType Directory -Path (Join-Path $previousRoot "src") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $currentRoot "src") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $previousRoot "config") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $currentRoot "config") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $previousRoot "runtime\Lib") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $currentRoot "runtime\Lib") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $previousRoot "runtime\Library") -Force | Out-Null
            New-Item -ItemType Directory -Path (Join-Path $currentRoot "runtime\Library") -Force | Out-Null
            Set-Content -LiteralPath (Join-Path $previousRoot "src\changed.txt") -Value "old" -NoNewline
            Set-Content -LiteralPath (Join-Path $previousRoot "src\deleted.txt") -Value "deleted" -NoNewline
            Set-Content -LiteralPath (Join-Path $currentRoot "src\changed.txt") -Value "new" -NoNewline
            Set-Content -LiteralPath (Join-Path $currentRoot "src\added.txt") -Value "added" -NoNewline
            Set-Content -LiteralPath (Join-Path $previousRoot "config\settings.toml") -Value "user-setting" -NoNewline
            Set-Content -LiteralPath (Join-Path $currentRoot "config\settings.toml") -Value "package-setting" -NoNewline
            Set-Content -LiteralPath (Join-Path $previousRoot "runtime\Lib\sample.pyc") -Value "old-bytecode" -NoNewline
            Set-Content -LiteralPath (Join-Path $currentRoot "runtime\Lib\sample.pyc") -Value "new-bytecode" -NoNewline
            Set-Content -LiteralPath (Join-Path $previousRoot "runtime\python.exe") -Value "old-python" -NoNewline
            Set-Content -LiteralPath (Join-Path $previousRoot "runtime\Library\changed.dll") -Value "old-runtime" -NoNewline
            Set-Content -LiteralPath (Join-Path $currentRoot "runtime\Library\changed.dll") -Value "new-runtime" -NoNewline
            & "C:\Program Files\7-Zip\7z.exe" a -t7z $previousArchive (Join-Path $previousRoot "*") | Out-Null
            Set-Content -LiteralPath $fullArchive -Value "full" -NoNewline

            $BuildRootPath = Join-Path $fixtureRoot "_build"
            $OutputRootPath = $fixtureRoot
            $Script:ReleaseVersion = "v2"
            $Script:ManifestPath = Join-Path $fixtureRoot "vsummary-manifest.json"
            $variant = @{
                Kind = "cpu"
                PackageRoot = $currentRoot
                FullArchive = $fullArchive
                RequirementFiles = @("requirements.txt", "requirements.cpu.txt")
                PythonRequirement = ">=3.11,<3.12"
            }

            $result = @(Build-DeltaPackage -Variant $variant -PreviousArchive $previousArchive -PreviousVersion "v1" -SevenZipExe "C:\Program Files\7-Zip\7z.exe")

            $result.Count | Should Be 1
            ($result[0] -is [hashtable]) | Should Be $true
            $result[0].From | Should Be "v1"
            $result[0].To | Should Be "v2"
            (Test-Path -LiteralPath $result[0].Archive) | Should Be $true
            ($result[0].Changes.modified -contains "src/changed.txt") | Should Be $true
            ($result[0].Changes.modified -contains "runtime/Library/changed.dll") | Should Be $true
            ($result[0].Changes.modified -contains "runtime/Lib/sample.pyc") | Should Be $false
            ($result[0].Changes.modified -contains "config/settings.toml") | Should Be $false
            $result[0].RuntimeChanged | Should Be $true

            Copy-RuntimeFromFullPackage -FullArchive $previousArchive -DestinationRoot (Join-Path $fixtureRoot "reused-runtime") -SevenZipExe "C:\Program Files\7-Zip\7z.exe"
            (Get-Content -LiteralPath (Join-Path $fixtureRoot "reused-runtime\Lib\sample.pyc") -Raw) | Should Be "old-bytecode"

            Write-ReleaseManifest -Variants @($variant) -Deltas @($result[0])
            $manifest = Get-Content -LiteralPath $Script:ManifestPath -Raw | ConvertFrom-Json
            $manifest.deltas.cpu.v1.to | Should Be "v2"
        }
        finally {
            $BuildRootPath = $originalBuildRoot
            $OutputRootPath = $originalOutputRoot
            $Script:ReleaseVersion = $originalReleaseVersion
            $Script:ManifestPath = $originalManifestPath
            Remove-Item -LiteralPath $fixtureRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
