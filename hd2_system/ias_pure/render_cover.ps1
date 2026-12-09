param([string] $Folder)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$inputImage = [Drawing.Image]::FromFile((Join-Path $Folder source))
if ([long]$inputImage.Width * $inputImage.Height -gt 32000000) { throw 'Cover dimensions exceed limit' }
if ($inputImage.PropertyIdList -contains 274) {
    $orientation = [BitConverter]::ToUInt16($inputImage.GetPropertyItem(274).Value, 0)
    $transforms = @(0, 0, 4, 2, 6, 5, 1, 7, 3)
    if ($orientation -in 2..8) { $inputImage.RotateFlip([Drawing.RotateFlipType]$transforms[$orientation]) }
}
$inputImage.Save((Join-Path $Folder preview.png), [Drawing.Imaging.ImageFormat]::Png)
$format = [Drawing.Imaging.PixelFormat]::Format32bppArgb
$edge = 384
$canvas = [Drawing.Bitmap]::new($edge, $edge, $format)
$graphics = [Drawing.Graphics]::FromImage($canvas)
$graphics.Clear([Drawing.Color]::FromArgb(255, 23, 30, 37))
$graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$scale = [Math]::Min(1, $edge / [Math]::Max($inputImage.Width, $inputImage.Height))
$w = [Math]::Max(1, [Math]::Round($inputImage.Width * $scale))
$h = [Math]::Max(1, [Math]::Round($inputImage.Height * $scale))
$graphics.DrawImage($inputImage, [int][Math]::Floor(($edge-$w)/2), [int][Math]::Floor(($edge-$h)/2), [int]$w, [int]$h)
$graphics.Dispose()
$inputImage.Dispose()
$file = [IO.File]::Create((Join-Path $Folder pixels))
try {
    for ($level = 0; $level -lt 9; $level++) {
        $rect = [Drawing.Rectangle]::new(0, 0, $edge, $edge)
        $bits = $canvas.LockBits($rect, [Drawing.Imaging.ImageLockMode]::ReadOnly, $format)
        $rgba = [byte[]]::new(4 * $edge * $edge)
        [Runtime.InteropServices.Marshal]::Copy($bits.Scan0, $rgba, 0, $rgba.Length)
        $canvas.UnlockBits($bits)
        for ($i = 0; $i -lt $rgba.Length; $i += 4) {
            $blue = $rgba[$i]
            $rgba[$i] = $rgba[$i+2]
            $rgba[$i+2] = $blue
        }
        $file.Write($rgba, 0, $rgba.Length)
        if ($level -lt 8) {
            $edge = [Math]::Max(1, [int][Math]::Floor($edge / 2))
            $next = [Drawing.Bitmap]::new($canvas, $edge, $edge)
            $canvas.Dispose()
            $canvas = $next
        }
    }
} finally {
    $canvas.Dispose()
    $file.Dispose()
}
