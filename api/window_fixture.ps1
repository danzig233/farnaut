# Disposable pair of windows for the opt-in desktop tests.
param([string]$Title, [string]$Log)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
# WinForms MouseMove.Button can reflect the physical mouse. Test the actual
# WM_MOUSEMOVE flag and require an intermediate point with MK_LBUTTON set.
Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @'
public class DragSurface : System.Windows.Forms.Panel {
    public bool Crossed { get; private set; }
    protected override void WndProc(ref System.Windows.Forms.Message m) {
        if (m.Msg == 0x201) Crossed = false;
        if (m.Msg == 0x200 && (m.WParam.ToInt64() & 1) != 0) {
            int x = (short)m.LParam.ToInt64();
            if (x > 100 && x < 280) Crossed = true;
        }
        base.WndProc(ref m);
    }
}
'@
$area = [Windows.Forms.Screen]::PrimaryScreen.WorkingArea
function New-TestWindow($suffix, $x) {
    $w = New-Object Windows.Forms.Form
    $w.Text = "$Title-$suffix"
    $w.StartPosition = 'Manual'
    $w.AutoScaleMode = 'None'
    $w.ClientSize = New-Object Drawing.Size(410,250)
    $w.Left = $area.Left + $x
    $w.Top = $area.Top + 45
    return $w
}
function Add-Item($owner, $kind, $text, $y) {
    $item = New-Object "Windows.Forms.$kind"
    $item.Text = $item.AccessibleName = $text
    $item.SetBounds(12,$y,380,30)
    $owner.Controls.Add($item)
    return $item
}
$editor = New-TestWindow Editor 480
$board = New-TestWindow Board 25
$field = Add-Item $editor TextBox Title 14
$save = Add-Item $editor Button Save 56
$result = Add-Item $editor Label Pending 104
$save.add_Click({
    [IO.File]::AppendAllText($Log,"Saved $($field.Text) " + $board.ContainsFocus + "`n")
    $result.Text = $result.AccessibleName = 'Saved'
    $save.Enabled = $false
})
$move = Add-Item $editor Button Reposition 148
$move.add_Click({ $editor.Top += 60 })
$mini = Add-Item $editor Button MinimizeEditor 190
$mini.add_Click({ $editor.WindowState = 'Minimized' })
$mini.Width = 184
$other = Add-Item $editor Button ShowBoard 190
$other.SetBounds(210,190,182,30)
$other.add_Click({ $board.Activate() })
$status = Add-Item $board Label Ready 12
$panel = New-Object DragSurface
$panel.SetBounds(12,48,380,170)
$board.Controls.Add($panel)
$panel.BackColor = [Drawing.Color]::White
$start = New-Object Drawing.Rectangle(22,55,60,60)
$goal = New-Object Drawing.Rectangle(292,45,80,80)
$script:held = $script:dropped = $false
$panel.add_Paint({
    $g = $_.Graphics
    $g.FillRectangle([Drawing.Brushes]::LightGreen,$goal)
    $circle = if ($script:dropped) { $goal } else { $start }
    $g.FillEllipse([Drawing.Brushes]::RoyalBlue,$circle)
})
$panel.add_MouseDown({
    $script:held = ($_.Button -eq 'Left' -and $start.Contains($_.Location))
})
$panel.add_MouseUp({
    if ($script:held -and $panel.Crossed -and $goal.Contains($_.Location)) {
        $script:dropped = $true
        $status.Text = $status.AccessibleName = 'Dropped'
        [IO.File]::AppendAllText($Log,"Dropped`n")
        $panel.Invalidate()
    }
    $script:held = $false
})
$board.add_Shown({ $editor.Show(); $board.Activate() })
[Windows.Forms.Application]::Run($board)
$editor.Dispose()
$board.Dispose()
