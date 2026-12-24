# 大肥魚 Skydive 常駐視覺定位引擎（Windows 原生 UIA ＋ Windows 11 離線 OCR，0 VRAM、零子行程啟動延遲）
# 透過 stdin/stdout 接收單行 JSON 請求並即時回傳單行 JSON 結果。
$ErrorActionPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Runtime.WindowsRuntime

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class DfyWinApi {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@

# 載入 WinRT 離線 OCR 引擎（繁體中文優先，英文備援；0 VRAM、純本機離線）
$script:OcrEngine = $null
$script:AsTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($op, $resultType) {
    $m = $script:AsTaskGeneric.MakeGenericMethod($resultType)
    $task = $m.Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

try {
    [void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    [void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    [void][Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
    $script:OcrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
} catch {
    $script:OcrEngine = $null
}

$aliasMap = @{
    "關閉" = @("關閉", "Close")
    "最小化" = @("最小化", "Minimize")
    "最大化" = @("最大化", "Maximize", "還原", "Restore")
    "儲存" = @("儲存", "Save")
    "搜尋" = @("搜尋", "Search")
    "設定" = @("設定", "Settings")
    "重新整理" = @("重新整理", "Refresh", "Reload")
}

function Get-Terms($kw) {
    if ($aliasMap.ContainsKey($kw)) { return $aliasMap[$kw] }
    return @($kw)
}

function Invoke-UiaLocate($kw) {
    $terms = Get-Terms $kw
    $hwnd = [DfyWinApi]::GetForegroundWindow()
    if ($hwnd -eq [IntPtr]::Zero) { return @{ ok = $false; error = "no_foreground" } }
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    if ($null -eq $root) { return @{ ok = $false; error = "no_root" } }
    $winTitle = [string]$root.Current.Name
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $best = $null
    $bestScore = 0
    $limit = [Math]::Min($all.Count, 300)
    for ($i = 0; $i -lt $limit; $i++) {
        $el = $all.Item($i)
        try {
            $name = [string]$el.Current.Name
            if ([string]::IsNullOrWhiteSpace($name)) { continue }
            $r = $el.Current.BoundingRectangle
            if ($r.Width -lt 8 -or $r.Height -lt 8 -or [double]::IsInfinity($r.Left) -or [double]::IsNaN($r.Left)) { continue }
            $score = 0
            foreach ($t in $terms) {
                if ($name -eq $t) { $score = [Math]::Max($score, 100) }
                elseif ($name.StartsWith($t, [System.StringComparison]::OrdinalIgnoreCase)) { $score = [Math]::Max($score, 80) }
                elseif ($name.IndexOf($t, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { $score = [Math]::Max($score, 60) }
            }
            if ($score -gt $bestScore) {
                $bestScore = $score
                $best = @{
                    ok = $true; window = $winTitle
                    x = [int]($r.Left + $r.Width / 2); y = [int]($r.Top + $r.Height / 2)
                    w = [int]$r.Width; h = [int]$r.Height
                    label = $name; source = "windows_uia"
                }
                if ($score -eq 100) { break }
            }
        } catch {}
    }
    if ($null -ne $best) { return $best }
    return @{ ok = $false; window = $winTitle; error = "uia_not_found" }
}

function Invoke-UiaSnapshot($maxItems) {
    if ($maxItems -le 0) { $maxItems = 60 }
    $hwnd = [DfyWinApi]::GetForegroundWindow()
    if ($hwnd -eq [IntPtr]::Zero) { return @{ ok = $false; error = "no_foreground" } }
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    if ($null -eq $root) { return @{ ok = $false; error = "no_root" } }
    $winTitle = [string]$root.Current.Name
    $interactive = @(
        "ControlType.Button", "ControlType.Edit", "ControlType.MenuItem",
        "ControlType.TabItem", "ControlType.Hyperlink", "ControlType.CheckBox",
        "ControlType.RadioButton", "ControlType.ComboBox", "ControlType.ListItem",
        "ControlType.TreeItem", "ControlType.SplitButton"
    )
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $items = New-Object System.Collections.Generic.List[object]
    $seen = @{}
    $scanLimit = [Math]::Min($all.Count, 450)
    for ($i = 0; $i -lt $scanLimit; $i++) {
        if ($items.Count -ge $maxItems) { break }
        $el = $all.Item($i)
        try {
            if ($el.Current.IsOffscreen) { continue }
            $ct = [string]$el.Current.ControlType.ProgrammaticName
            if ($interactive -notcontains $ct) { continue }
            $name = ([string]$el.Current.Name).Trim()
            if ([string]::IsNullOrWhiteSpace($name)) { continue }
            $r = $el.Current.BoundingRectangle
            if ($r.Width -lt 10 -or $r.Height -lt 10 -or [double]::IsInfinity($r.Left) -or [double]::IsNaN($r.Left)) { continue }
            $cx = [int]($r.Left + $r.Width / 2)
            $cy = [int]($r.Top + $r.Height / 2)
            if ($cx -lt 0 -or $cy -lt 0) { continue }
            $key = "$([int]($cx / 12))_$([int]($cy / 12))"
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            $shortType = $ct -replace '^ControlType\.', ''
            if ($name.Length -gt 48) { $name = $name.Substring(0, 48) }
            $items.Add(@{
                id = ($items.Count + 1)
                type = $shortType
                name = $name
                x = $cx; y = $cy
                w = [int]$r.Width; h = [int]$r.Height
            })
        } catch {}
    }
    return @{ ok = $true; window = $winTitle; count = $items.Count; elements = $items }
}

function Invoke-OcrLocate($kw, $imgPath, $scaleX, $scaleY) {
    if ($null -eq $script:OcrEngine) { return @{ ok = $false; error = "ocr_unavailable" } }
    if (-not (Test-Path -LiteralPath $imgPath)) { return @{ ok = $false; error = "img_missing" } }
    $terms = Get-Terms $kw
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocrRes = Await-WinRT ($script:OcrEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()

        $best = $null
        $bestScore = 0
        $samples = New-Object System.Collections.Generic.List[string]
        foreach ($line in $ocrRes.Lines) {
            $ltxt = [string]$line.Text
            if ($samples.Count -lt 10 -and $ltxt.Length -ge 2) { $samples.Add($ltxt.Substring(0, [Math]::Min(24, $ltxt.Length))) }
            # 先比對單詞（最精準座標）
            foreach ($w in $line.Words) {
                $wt = [string]$w.Text
                $score = 0
                foreach ($t in $terms) {
                    if ($wt -eq $t) { $score = [Math]::Max($score, 100) }
                    elseif ($wt.IndexOf($t, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { $score = [Math]::Max($score, 85) }
                }
                if ($score -gt $bestScore) {
                    $r = $w.BoundingRect
                    $bestScore = $score
                    $best = @{
                        ok = $true
                        x = [int](($r.X + $r.Width / 2.0) * $scaleX)
                        y = [int](($r.Y + $r.Height / 2.0) * $scaleY)
                        w = [int]([Math]::Max(36, $r.Width * $scaleX + 16))
                        h = [int]([Math]::Max(28, $r.Height * $scaleY + 12))
                        label = $wt; source = "windows_ocr"
                    }
                }
            }
            # 再比對整行（支援無空格中文詞彙如「剪片工作室」）
            $compact = $ltxt -replace '\s+', ''
            foreach ($t in $terms) {
                $tc = $t -replace '\s+', ''
                if ($compact.IndexOf($tc, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -and 75 -gt $bestScore) {
                    $words = $line.Words
                    if ($words.Count -gt 0) {
                        $minX = ($words | ForEach-Object { $_.BoundingRect.X } | Measure-Object -Minimum).Minimum
                        $minY = ($words | ForEach-Object { $_.BoundingRect.Y } | Measure-Object -Minimum).Minimum
                        $maxX = ($words | ForEach-Object { $_.BoundingRect.X + $_.BoundingRect.Width } | Measure-Object -Maximum).Maximum
                        $maxY = ($words | ForEach-Object { $_.BoundingRect.Y + $_.BoundingRect.Height } | Measure-Object -Maximum).Maximum
                        $bestScore = 75
                        $best = @{
                            ok = $true
                            x = [int]((($minX + $maxX) / 2.0) * $scaleX)
                            y = [int]((($minY + $maxY) / 2.0) * $scaleY)
                            w = [int]([Math]::Max(48, ($maxX - $minX) * $scaleX + 16))
                            h = [int]([Math]::Max(30, ($maxY - $minY) * $scaleY + 12))
                            label = $ltxt.Substring(0, [Math]::Min(32, $ltxt.Length)); source = "windows_ocr"
                        }
                    }
                }
            }
        }
        if ($null -ne $best) { return $best }
        return @{ ok = $false; error = "ocr_not_found"; samples = $samples }
    } catch {
        return @{ ok = $false; error = ("ocr_err:" + $_.Exception.Message) }
    }
}

function Invoke-OcrReadScreen($imgPath) {
    if ($null -eq $script:OcrEngine) { return @{ ok = $false; error = "ocr_unavailable" } }
    if (-not (Test-Path -LiteralPath $imgPath)) { return @{ ok = $false; error = "img_missing" } }
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocrRes = Await-WinRT ($script:OcrEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()
        $lines = New-Object System.Collections.Generic.List[string]
        foreach ($line in $ocrRes.Lines) {
            $t = [string]$line.Text
            if (-not [string]::IsNullOrWhiteSpace($t)) { $lines.Add($t.Trim()) }
        }
        $joined = ($lines -join "`n")
        if ($joined.Length -gt 3000) { $joined = $joined.Substring(0, 3000) }
        return @{ ok = $true; text = $joined; lines = $lines.Count }
    } catch {
        return @{ ok = $false; error = ("ocr_read_err:" + $_.Exception.Message) }
    }
}

# 告知主程序已就緒
[Console]::Out.WriteLine((@{ ready = $true; ocr = ($null -ne $script:OcrEngine) } | ConvertTo-Json -Compress))
[Console]::Out.Flush()

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $req = $line | ConvertFrom-Json
        $op = [string]$req.op
        if ($op -eq "ping") {
            $resp = @{ ok = $true; ocr = ($null -ne $script:OcrEngine) }
        } elseif ($op -eq "uia") {
            $resp = Invoke-UiaLocate ([string]$req.goal)
        } elseif ($op -eq "snapshot") {
            $lim = if ($req.limit) { [int]$req.limit } else { 60 }
            $resp = Invoke-UiaSnapshot $lim
        } elseif ($op -eq "ocr") {
            $sx = if ($req.sx) { [double]$req.sx } else { 1.0 }
            $sy = if ($req.sy) { [double]$req.sy } else { 1.0 }
            $resp = Invoke-OcrLocate ([string]$req.goal) ([string]$req.img) $sx $sy
        } elseif ($op -eq "read_screen") {
            $resp = Invoke-OcrReadScreen ([string]$req.img)
        } else {
            $resp = @{ ok = $false; error = "unknown_op" }
        }
    } catch {
        $resp = @{ ok = $false; error = $_.Exception.Message }
    }
    [Console]::Out.WriteLine(($resp | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
