# Gera os icones PNG locais do menu. Nao participa da execucao do plugin.
Add-Type -AssemblyName System.Drawing
$outputDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$icons = @('menu', 'cut', 'film', 'type', 'clapper', 'audio', 'shield', 'brain')
$states = @(
    @{ Suffix = ''; Color = '#A1A1AA' },
    @{ Suffix = '_active'; Color = '#ED145B' }
)

foreach ($icon in $icons) {
    foreach ($state in $states) {
        $bitmap = [System.Drawing.Bitmap]::new(80, 80)
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $graphics.Clear([System.Drawing.Color]::Transparent)
        $color = [System.Drawing.ColorTranslator]::FromHtml($state.Color)
        $pen = [System.Drawing.Pen]::new($color, 6)
        $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
        $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
        $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
        $brush = [System.Drawing.SolidBrush]::new($color)
        try {
            switch ($icon) {
                'menu' {
                    foreach ($y in @(23, 40, 57)) { $graphics.DrawLine($pen, 17, $y, 63, $y) }
                }
                'cut' {
                    $graphics.DrawEllipse($pen, 13, 45, 17, 17)
                    $graphics.DrawEllipse($pen, 50, 45, 17, 17)
                    $graphics.DrawLine($pen, 27, 47, 58, 16)
                    $graphics.DrawLine($pen, 53, 47, 22, 16)
                }
                'film' {
                    $graphics.DrawRectangle($pen, 15, 15, 50, 50)
                    $graphics.DrawLine($pen, 27, 16, 27, 64)
                    $graphics.DrawLine($pen, 53, 16, 53, 64)
                    foreach ($y in @(23, 39, 55)) {
                        $graphics.FillRectangle($brush, 18, $y, 5, 6)
                        $graphics.FillRectangle($brush, 57, $y, 5, 6)
                    }
                }
                'type' {
                    $graphics.DrawLine($pen, 16, 20, 64, 20)
                    $graphics.DrawLine($pen, 40, 20, 40, 62)
                    $graphics.DrawLine($pen, 28, 62, 52, 62)
                    $graphics.DrawLine($pen, 16, 20, 16, 28)
                    $graphics.DrawLine($pen, 64, 20, 64, 28)
                }
                'clapper' {
                    $graphics.DrawRectangle($pen, 15, 32, 50, 33)
                    $graphics.DrawLine($pen, 15, 30, 62, 16)
                    $graphics.DrawLine($pen, 16, 20, 63, 6)
                    $graphics.DrawLine($pen, 17, 20, 20, 29)
                    $graphics.DrawLine($pen, 63, 6, 65, 16)
                    $graphics.DrawLine($pen, 31, 16, 36, 25)
                    $graphics.DrawLine($pen, 47, 11, 52, 20)
                }
                'audio' {
                    $heights = @(14, 27, 45, 23, 47, 29, 14)
                    for ($index = 0; $index -lt $heights.Count; $index++) {
                        $x = 16 + 8 * $index
                        $half = [int]($heights[$index] / 2)
                        $graphics.DrawLine($pen, $x, 40 - $half, $x, 40 + $half)
                    }
                }
                'shield' {
                    $points = @(@(40, 12, 64, 23), @(64, 23, 59, 49), @(59, 49, 40, 66), @(40, 66, 21, 49), @(21, 49, 16, 23), @(16, 23, 40, 12))
                    foreach ($line in $points) { $graphics.DrawLine($pen, $line[0], $line[1], $line[2], $line[3]) }
                    $graphics.DrawLine($pen, 29, 39, 37, 47)
                    $graphics.DrawLine($pen, 37, 47, 53, 31)
                }
                'brain' {
                    $graphics.DrawArc($pen, 16, 17, 28, 46, 80, 265)
                    $graphics.DrawArc($pen, 36, 17, 28, 46, 195, 265)
                    $graphics.DrawLine($pen, 40, 18, 40, 62)
                    $graphics.DrawArc($pen, 24, 28, 15, 16, 180, 180)
                    $graphics.DrawArc($pen, 41, 33, 15, 16, 0, 180)
                    $graphics.DrawLine($pen, 24, 54, 32, 59)
                    $graphics.DrawLine($pen, 48, 59, 56, 54)
                }
            }
            $path = Join-Path $outputDirectory "nav_$icon$($state.Suffix).png"
            $bitmap.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
        } finally {
            $brush.Dispose()
            $pen.Dispose()
            $graphics.Dispose()
            $bitmap.Dispose()
        }
    }
}
