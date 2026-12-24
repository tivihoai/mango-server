// MangoOverlay - lop phu ON-DEMAND cua MangoMCP tren Windows (Client 2.3.1).
// KHONG thuong tru: khong pill/tray/process khi idle. Chi duoc spawn khi
// busy/notify/guide/dry-run can ve; het trang thai + grace thi tu thoat.
// Trang thai doc tu file JSON (overlay_state.json), kiem tra moi 200 ms.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

static class State
{
    public static string PathFile = @"C:\MangoMCP\overlay_state.json";
    public static bool Busy = false;
    public static string Message = "";
    public static string Toast = "";
    public static long ToastUntil = 0;
    // Guide/dry-run marker (Client 2.3.0): chi ve, khong thao tac.
    public static bool MarkerOn = false;
    public static int MarkerX = 0, MarkerY = 0;
    public static int MarkerW = 60, MarkerH = 60;
    public static string MarkerLabel = "";
    public static string MarkerShape = "circle";
    public static string MarkerStyle = "guide";
    public static bool Shutdown = false;
    public static bool VisibleFlag = false;
    public static bool Active
    {
        get { return !Shutdown && (Busy || !string.IsNullOrEmpty(Toast) || MarkerOn); }
    }

    public static void Poll()
    {
        try
        {
            if (!File.Exists(PathFile))
            {
                Busy = false; Toast = ""; MarkerOn = false; return;
            }
            string text = File.ReadAllText(PathFile);
            var js = new JavaScriptSerializer();
            var d = js.Deserialize<Dictionary<string, object>>(text);
            long now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            Shutdown = d.ContainsKey("shutdown") && Convert.ToBoolean(d["shutdown"]);
            VisibleFlag = d.ContainsKey("visible") && Convert.ToBoolean(d["visible"]);
            long busyUntil = d.ContainsKey("busy_until") ? Convert.ToInt64(d["busy_until"]) : 0;
            Busy = busyUntil > now;
            Message = d.ContainsKey("message") ? Convert.ToString(d["message"]) : "";
            ToastUntil = d.ContainsKey("toast_until") ? Convert.ToInt64(d["toast_until"]) : 0;
            Toast = (ToastUntil > now && d.ContainsKey("toast")) ? Convert.ToString(d["toast"]) : "";
            MarkerOn = false;
            if (d.ContainsKey("marker") && d["marker"] is Dictionary<string, object>)
            {
                var m = (Dictionary<string, object>)d["marker"];
                long until = m.ContainsKey("until") ? Convert.ToInt64(m["until"]) : 0;
                if (until > now)
                {
                    MarkerOn = true;
                    MarkerX = m.ContainsKey("x") ? Convert.ToInt32(m["x"]) : 0;
                    MarkerY = m.ContainsKey("y") ? Convert.ToInt32(m["y"]) : 0;
                    MarkerLabel = m.ContainsKey("label") ? Convert.ToString(m["label"]) : "";
                    MarkerShape = m.ContainsKey("shape") ? Convert.ToString(m["shape"]) : "circle";
                    MarkerStyle = m.ContainsKey("style") ? Convert.ToString(m["style"]) : "guide";
                    MarkerW = 60; MarkerH = 60;
                    if (m.ContainsKey("rect") && m["rect"] is System.Collections.ArrayList)
                    {
                        var r = (System.Collections.ArrayList)m["rect"];
                        if (r.Count >= 4)
                        {
                            MarkerX = Convert.ToInt32(r[0]) + Convert.ToInt32(r[2]) / 2;
                            MarkerY = Convert.ToInt32(r[1]) + Convert.ToInt32(r[3]) / 2;
                            MarkerW = Math.Max(40, Convert.ToInt32(r[2]));
                            MarkerH = Math.Max(32, Convert.ToInt32(r[3]));
                        }
                    }
                }
            }
        }
        catch { /* file đang được ghi dở: bỏ qua lượt này */ }
    }
}

class ClickThroughForm : Form
{
    protected override CreateParams CreateParams
    {
        get
        {
            CreateParams cp = base.CreateParams;
            cp.ExStyle |= 0x20;        // WS_EX_TRANSPARENT: click xuyên qua (phải đi cùng WS_EX_LAYERED)
            cp.ExStyle |= 0x80000;     // WS_EX_LAYERED: bắt buộc để xuyên thấu chuột + vẽ được khi đã đặt Opacity
            cp.ExStyle |= 0x08000000;  // WS_EX_NOACTIVATE: không giành focus
            cp.ExStyle |= 0x80;        // WS_EX_TOOLWINDOW: ẩn khỏi Alt+Tab
            return cp;
        }
    }
    protected override bool ShowWithoutActivation { get { return true; } }
}

class BorderForm : ClickThroughForm
{
    private bool bright = true;
    public BorderForm()
    {
        FormBorderStyle = FormBorderStyle.None;
        Bounds = Screen.PrimaryScreen.Bounds;
        TopMost = true;
        BackColor = Color.Magenta;
        TransparencyKey = Color.Magenta;
        var t = new System.Windows.Forms.Timer { Interval = 650 };
        t.Tick += (s, e) => { bright = !bright; Invalidate(); };
        t.Start();
    }
    protected override void OnPaint(PaintEventArgs e)
    {
        // Xanh lá mềm, chớp luân phiên hai sắc độ cho cảm giác "thở"
        Color c = bright ? Color.FromArgb(46, 204, 113) : Color.FromArgb(140, 240, 190);
        using (var pen = new Pen(c, 9))
        {
            var r = new Rectangle(5, 5, Width - 11, Height - 11);
            e.Graphics.DrawRectangle(pen, r);
        }
    }
}

class PillForm : ClickThroughForm
{
    private Label label;
    private Panel dot;
    public PillForm()
    {
        FormBorderStyle = FormBorderStyle.None;
        TopMost = true;
        BackColor = Color.FromArgb(24, 26, 32);
        Opacity = 0.97; // kích hoạt pipeline layered (bắt buộc khi có WS_EX_LAYERED)
        Size = new Size(252, 34);
        StartPosition = FormStartPosition.Manual;
        Location = new Point((Screen.PrimaryScreen.Bounds.Width - Width) / 2, 8);
        dot = new Panel { Size = new Size(11, 11), Location = new Point(12, 12), BackColor = Color.FromArgb(46, 204, 113) };
        label = new Label
        {
            Text = "Bot đang điều khiển máy",
            ForeColor = Color.White,
            Font = new Font("Segoe UI", 10, FontStyle.Regular),
            Location = new Point(30, 7),
            AutoSize = true
        };
        Controls.Add(dot);
        Controls.Add(label);
    }
    public void RefreshState()
    {
        if (State.Busy)
        {
            label.Text = "Bot đang điều khiển máy";
            dot.BackColor = Color.FromArgb(255, 170, 0);
        }
        else
        {
            label.Text = "Bot đang điều khiển máy";
            dot.BackColor = Color.FromArgb(46, 204, 113);
        }
    }
}

class BannerForm : ClickThroughForm
{
    private Label label;
    public BannerForm()
    {
        FormBorderStyle = FormBorderStyle.None;
        TopMost = true;
        Opacity = 0.99; // KHÔNG để 1.0: WinForms sẽ bỏ qua thuộc tính layered khiến cửa sổ tàng hình
        BackColor = Color.FromArgb(46, 204, 113);
        Size = new Size(560, 46);
        StartPosition = FormStartPosition.Manual;
        Location = new Point((Screen.PrimaryScreen.Bounds.Width - Width) / 2, 50);
        label = new Label
        {
            Text = "BOT ĐANG SỬ DỤNG MÁY — XIN ĐỪNG THAO TÁC",
            ForeColor = Color.FromArgb(10, 40, 22),
            Font = new Font("Segoe UI", 13, FontStyle.Bold),
            TextAlign = ContentAlignment.MiddleCenter,
            Dock = DockStyle.Fill
        };
        Controls.Add(label);
    }
    public void RefreshState()
    {
        label.Text = string.IsNullOrEmpty(State.Message)
            ? "BOT ĐANG SỬ DỤNG MÁY — XIN ĐỪNG THAO TÁC"
            : State.Message;
    }
}

class ToastForm : ClickThroughForm
{
    private Label label;
    public ToastForm()
    {
        FormBorderStyle = FormBorderStyle.None;
        TopMost = true;
        Opacity = 0.97;
        BackColor = Color.FromArgb(24, 26, 32);
        Size = new Size(520, 44);
        StartPosition = FormStartPosition.Manual;
        var b = Screen.PrimaryScreen.Bounds;
        Location = new Point((b.Width - Width) / 2, b.Height - 110);
        label = new Label
        {
            ForeColor = Color.White,
            Font = new Font("Segoe UI", 11, FontStyle.Regular),
            TextAlign = ContentAlignment.MiddleCenter,
            Dock = DockStyle.Fill
        };
        Controls.Add(label);
    }
    public void RefreshState() { label.Text = State.Toast; }
}

class MarkerForm : ClickThroughForm
{
    public MarkerForm()
    {
        FormBorderStyle = FormBorderStyle.None;
        Bounds = Screen.PrimaryScreen.Bounds;
        TopMost = true;
        BackColor = Color.Magenta;
        TransparencyKey = Color.Magenta;
        Opacity = 0.99;
    }
    protected override void OnPaint(PaintEventArgs e)
    {
        if (!State.MarkerOn) return;
        Color c = State.MarkerStyle == "dry_run"
            ? Color.FromArgb(245, 158, 11) : Color.FromArgb(34, 197, 94);
        int x = State.MarkerX - State.MarkerW / 2;
        int y = State.MarkerY - State.MarkerH / 2;
        using (var pen = new Pen(c, 4))
        {
            if (State.MarkerShape == "box")
                e.Graphics.DrawRectangle(pen, x, y, State.MarkerW, State.MarkerH);
            else if (State.MarkerShape == "arrow")
            {
                e.Graphics.DrawEllipse(pen, x, y, State.MarkerW, State.MarkerH);
                e.Graphics.DrawLine(pen, State.MarkerX, Math.Max(0, y - 70),
                                    State.MarkerX, y);
                e.Graphics.DrawLine(pen, State.MarkerX - 12, y - 16,
                                    State.MarkerX, y);
                e.Graphics.DrawLine(pen, State.MarkerX + 12, y - 16,
                                    State.MarkerX, y);
            }
            else
                e.Graphics.DrawEllipse(pen, x, y, State.MarkerW, State.MarkerH);
        }
        if (!string.IsNullOrEmpty(State.MarkerLabel))
        {
            using (var font = new Font("Segoe UI", 12, FontStyle.Bold))
            using (var brush = new SolidBrush(c))
            {
                var size = e.Graphics.MeasureString(State.MarkerLabel, font);
                float lx = Math.Max(4, Math.Min(Width - size.Width - 4,
                                                State.MarkerX - size.Width / 2));
                float ly = Math.Min(Height - size.Height - 4,
                                    y + State.MarkerH + 6);
                e.Graphics.FillRectangle(Brushes.Black, lx - 4, ly - 2,
                                         size.Width + 8, size.Height + 4);
                e.Graphics.DrawString(State.MarkerLabel, font, brush, lx, ly);
            }
        }
    }
}

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        bool created;
        using (var mutex = new Mutex(true, "MangoOverlaySingleInstance", out created))
        {
            if (!created) return; // đã có một bản đang chạy
            if (args.Length > 0) State.PathFile = args[0];
            Application.EnableVisualStyles();

            var pill = new PillForm();
            var border = new BorderForm();
            var banner = new BannerForm();
            var toast = new ToastForm();
            var marker = new MarkerForm();
            // On-demand: moi cua so deu an luc khoi dong, ke ca pill.
            pill.Hide(); border.Hide(); banner.Hide(); toast.Hide(); marker.Hide();
            DateTime startedAt = DateTime.UtcNow;
            DateTime lastActiveAt = DateTime.MinValue;
            const double IdleGraceSeconds = 3.0;
            const double NeverActiveGraceSeconds = 5.0;

            var tray = new NotifyIcon
            {
                Icon = SystemIcons.Information,
                Text = "MangoMCP Overlay",
                Visible = false
            };
            var menu = new ContextMenuStrip();
            menu.Items.Add("MangoMCP overlay (on-demand)", null, null).Enabled = false;
            menu.Items.Add("Thoát lớp phủ", null, (s, e) => Application.Exit());
            tray.ContextMenuStrip = menu;

            var timer = new System.Windows.Forms.Timer { Interval = 200 };
            timer.Tick += (s, e) =>
            {
                State.Poll();
                if (State.Shutdown) { Application.Exit(); return; }
                if (State.Active) lastActiveAt = DateTime.UtcNow;
                tray.Visible = State.Active;
                pill.RefreshState();
                if (State.Busy)
                {
                    if (!pill.Visible) pill.Show();
                    if (!border.Visible) border.Show();
                    banner.RefreshState();
                    if (!banner.Visible) banner.Show();
                }
                else
                {
                    if (pill.Visible) pill.Hide();
                    if (border.Visible) border.Hide();
                    if (banner.Visible) banner.Hide();
                }
                if (!string.IsNullOrEmpty(State.Toast))
                {
                    toast.RefreshState();
                    if (!toast.Visible) toast.Show();
                }
                else if (toast.Visible) toast.Hide();
                if (State.MarkerOn)
                {
                    if (!marker.Visible) marker.Show();
                    marker.Invalidate();
                }
                else if (marker.Visible) marker.Hide();
                // Tu thoat khi idle: da tung active thi sau grace ke tu
                // luc het busy/toast/marker; spawn ma khong bao gio
                // active (state cu/rong) thi thoat sau grace ngan.
                if (!State.Active)
                {
                    if (lastActiveAt != DateTime.MinValue &&
                        (DateTime.UtcNow - lastActiveAt).TotalSeconds >= IdleGraceSeconds)
                    { Application.Exit(); return; }
                    if (lastActiveAt == DateTime.MinValue &&
                        (DateTime.UtcNow - startedAt).TotalSeconds >= NeverActiveGraceSeconds)
                    { Application.Exit(); return; }
                }
            };
            timer.Start();

            // Khong dung pill lam main form (pill phai an khi idle).
            Application.Run();
        }
    }
}
