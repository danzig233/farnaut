# Local, disposable test window for the opt-in desktop tests.
param([string]$Title, [string]$ScreenName, [switch]$Advanced, [switch]$Background, [switch]$Sequence)
Add-Type -AssemblyName System.Windows.Forms
if ($Background) {
    Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @'
public class BackgroundForm : System.Windows.Forms.Form {
    protected override bool ShowWithoutActivation { get { return true; } }
}
'@
    $form = New-Object BackgroundForm
} else { $form = New-Object Windows.Forms.Form }
$form.Text = $Title
$form.ClientSize = New-Object Drawing.Size(420, 195)
$form.StartPosition = 'Manual'
$display = [Windows.Forms.Screen]::AllScreens | Where-Object { $_.DeviceName -eq $ScreenName }
if (!$display) { throw 'Monitor unavailable' }
$form.Left = $display.Bounds.X + 50
$form.Top = $display.Bounds.Y + 50
$form.TopMost = !$Background
function Add-TestControl($kind, $name, $y) {
    $item = New-Object "Windows.Forms.$kind"
    $item.AccessibleName = $name
    $item.Text = $name
    $item.SetBounds(15, $y, 350, 30)
    $form.Controls.Add($item)
    return $item
}
$field = Add-TestControl TextBox DemoField 10
$protected = Add-TestControl TextBox IgnorePassword 45
$protected.UseSystemPasswordChar = $true
$save = Add-TestControl Button DemoSave 80
$status = Add-TestControl Label Pending 115
$close = Add-TestControl Button DemoClose 150
if ($Advanced) {
    $form.ClientSize = New-Object Drawing.Size(720, 470)
    $save.Enabled = $false
    $field.add_TextChanged({ $save.Enabled = ($field.Text -eq 'demo value') })
    $check = Add-TestControl CheckBox DemoChoice 190
    $open = Add-TestControl Button DemoConfirm 225
    $slow = Add-TestControl Button DemoPauseApp 255
    $slowTimer = New-Object Windows.Forms.Timer
    $slowTimer.Interval = 350
    $slowTimer.add_Tick({
        $slowTimer.Stop()
        $form.Text = "$Title-stalled"
        [Threading.Thread]::Sleep(6000)
        $form.Text = $Title
    })
    $slow.add_Click({ $slowTimer.Start() })
    $open.add_Click({
        $confirm = New-Object Windows.Forms.Form
        $confirm.Text = "$Title-confirm"
        $confirm.StartPosition = 'CenterParent'
        $dismiss = New-Object Windows.Forms.Button
        $dismiss.Text = 'DemoDismiss'
        $dismiss.Width = 180
        $dismiss.add_Click({ $confirm.Close() })
        $confirm.Controls.Add($dismiss)
        [void]$confirm.ShowDialog($form)
        $confirm.Dispose()
    })
    $later = Add-TestControl Button DemoLater 440
    $timer = New-Object Windows.Forms.Timer
    $timer.Interval = 600
    $timer.add_Tick({
        $timer.Stop()
        $status.Text = $status.AccessibleName = "DelayedReceipt"
    })
    $later.add_Click({ $timer.Start() })
    $canvas = New-Object Windows.Forms.Panel
    $canvas.SetBounds(10, 280, 680, 150)
    $canvas.BackColor = [Drawing.Color]::White
    $canvas.add_MouseDown({ $status.Text = $status.AccessibleName = "Down" + $_.Button })
    $canvas.add_MouseUp({ $status.Text = $status.AccessibleName = "Up" + $_.Button })
    $canvas.add_MouseWheel({ $status.Text = $status.AccessibleName = "Wheel" + $_.Delta })
    $canvas.add_MouseMove({
        if ($_.Button -ne 'None') { $status.Text = $status.AccessibleName = 'Dragging' }
    })
    $canvas.add_Paint({
        $font = New-Object Drawing.Font('Segoe UI', 36)
        $_.Graphics.DrawString('REPORT 2026', $font, [Drawing.Brushes]::Black, 20, 20)
        $font.Dispose()
    })
    $form.Controls.Add($canvas)
}
if ($Sequence) {
    $form.ClientSize = New-Object Drawing.Size(420, 315)
    $review = Add-TestControl Button DemoReview 190
    $finish = Add-TestControl Button DemoFinish 225
    $review.Enabled = $finish.Enabled = $false
    $review.add_Click({
        if ($status.Text -eq 'DemoSaved') {
            $review.Enabled = $false
            $status.Text = $status.AccessibleName = 'DemoReviewed'
            $finish.Enabled = $true
        }
    })
    $finish.add_Click({
        if ($status.Text -eq 'DemoReviewed') {
            $finish.Enabled = $false
            $status.Text = $status.AccessibleName = 'DemoFinished'
        }
    })
}
$save.add_Click({
    if ($field.Text -eq 'demo value') {
        $status.Text = $status.AccessibleName = 'DemoSaved'
        if ($Sequence) { $review.Enabled = $true }
        $save.Enabled = $false
    }
})
$close.add_Click({ $form.Close() })
if ($Background) {
    [Windows.Forms.Application]::Run($form)
} else {
    $form.add_Shown({ $form.Activate(); $field.Focus() })
    [void]$form.ShowDialog()
}
$form.Dispose()
