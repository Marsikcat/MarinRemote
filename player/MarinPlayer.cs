// Windowed WebView2 controller inside the Qt player's native child window.
// The parent owns the session. Only numeric playback samples cross the process boundary.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

internal sealed class MarinPlayer {
    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    readonly IntPtr parent;
    readonly string profile;
    readonly StreamWriter output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 16384 };
    readonly List<CoreWebView2Frame> frames = new List<CoreWebView2Frame>();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 200 };
    CoreWebView2Controller controller;
    CoreWebView2 web;
    string script, pending;
    int generation;
    bool sampling, found, exiting;
    CoreWebView2Frame selected;

    MarinPlayer(IntPtr handle, string folder) {
        parent = handle;
        profile = folder;
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("media.js"))
        using (var reader = new StreamReader(stream)) script = reader.ReadToEnd();
    }

    [STAThread]
    static void Main(string[] args) {
        long handle;
        if (args.Length != 2 || !long.TryParse(args[0], out handle)) return;
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) {}
        Application.EnableVisualStyles();
        SynchronizationContext.SetSynchronizationContext(new WindowsFormsSynchronizationContext());
        var player = new MarinPlayer(new IntPtr(handle), args[1]);
        Application.ThreadException += (s, e) => player.Fail(e.Exception);
        SynchronizationContext.Current.Post(_ => player.Start(), null);
        Application.Run();
    }

    void Send(object message) {
        if (exiting) return;
        try { output.WriteLine(json.Serialize(message)); }
        catch (IOException) { Quit(); }
    }

    void Quit() {
        if (exiting) return;
        exiting = true;
        timer.Stop();
        if (controller != null) controller.Close();
        Application.ExitThread();
    }

    void Fail(Exception e) {
        Send(new { kind = "error", reason = e is WebView2RuntimeNotFoundException ? "runtime" : "player",
                   error = e.GetType().Name, code = e.HResult });
        Quit();
    }

    Uri localVideo;
    bool Allowed(string url) {
        if (localVideo != null) {
            Uri requested;
            return Uri.TryCreate(url, UriKind.Absolute, out requested) && requested == localVideo;
        }
        Uri uri;
        if (!Uri.TryCreate(url, UriKind.Absolute, out uri) || uri.Scheme != "https"
            || !uri.IsDefaultPort || uri.UserInfo != "" || uri.IsLoopback
            || uri.HostNameType != UriHostNameType.Dns) return false;
        var host = uri.IdnHost.TrimEnd('.').ToLowerInvariant();
        int dot = host.LastIndexOf('.');
        if (dot < 1) return false;
        switch (host.Substring(dot + 1)) {
            case "localhost": case "internal": case "local": case "lan": case "home": case "arpa":
                return false;
            default: return true;
        }
    }

    async void Start() {
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, profile, null);
            var options = env.CreateCoreWebView2ControllerOptions();
            options.IsInPrivateModeEnabled = true;
            controller = await env.CreateCoreWebView2ControllerAsync(parent, options);
            web = controller.CoreWebView2;
            web.Settings.AreHostObjectsAllowed = false;
            web.Settings.IsWebMessageEnabled = false;
            web.Settings.AreDefaultScriptDialogsEnabled = false;
            web.Settings.AreDevToolsEnabled = false;
            web.Settings.IsPasswordAutosaveEnabled = false;
            web.Settings.IsGeneralAutofillEnabled = false;
            web.NewWindowRequested += (s, e) => e.Handled = true;
            web.DownloadStarting += (s, e) => { e.Cancel = true; e.Handled = true; };
            web.LaunchingExternalUriScheme += (s, e) => e.Cancel = true;
            web.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
            web.NavigationStarting += (s, e) => {
                if (!Allowed(e.Uri)) { e.Cancel = true; return; }
                generation++;
                pending = null;
                found = false;
                frames.Clear();
                Send(new { kind = "loading" });
            };
            web.SourceChanged += (s, e) => {
                if (localVideo == null && Allowed(web.Source)) Send(new { kind = "domain", domain = new Uri(web.Source).IdnHost });
            };
            web.NavigationCompleted += (s, e) => Send(new { kind = e.IsSuccess ? "loaded" : "failed" });
            web.FrameCreated += (s, e) => Frame(e.Frame);
            web.ContainsFullScreenElementChanged += (s, e) =>
                Send(new { kind = "fullscreen", on = web.ContainsFullScreenElement });
            controller.AcceleratorKeyPressed += (s, e) => {
                if (e.VirtualKey != 122 && e.VirtualKey != 27) return;
                if (e.KeyEventKind == CoreWebView2KeyEventKind.KeyDown)
                    Send(new { kind = e.VirtualKey == 122 ? "toggle" : "escape" });
                if (e.VirtualKey == 122) e.Handled = true;
            };
            controller.DefaultBackgroundColor = Color.FromArgb(22, 23, 27);
            Resize();
            controller.IsVisible = true;
            timer.Tick += (s, e) => { Resize(); Sample(); };
            timer.Start();
            Send(new { kind = "ready" });
            var context = SynchronizationContext.Current;
            var reader = new Thread(() => Listen(context)) { IsBackground = true };
            reader.Start();
        } catch (Exception e) { Fail(e); }
    }

    void Frame(CoreWebView2Frame frame) {
        if (frames.Count >= 48) return;
        frames.Add(frame);
        frame.Destroyed += (s, e) => frames.Remove(frame);
        frame.FrameCreated += (s, e) => Frame(e.Frame);
        frame.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
    }

    void Resize() {
        Rect rect;
        if (!GetClientRect(parent, out rect)) { Quit(); return; }
        var bounds = new Rectangle(0, 0, rect.Right, rect.Bottom);
        if (controller.Bounds != bounds) controller.Bounds = bounds;
    }

    void Listen(SynchronizationContext context) {
        try {
            using (var input = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8)) {
                string line;
                while ((line = input.ReadLine()) != null) {
                    context.Post(data => Command((string)data), line);
                }
            }
        } catch (IOException) {}
        context.Post(_ => Quit(), null);
    }

    void Command(string line) {
        if (exiting) return;
        var m = json.Deserialize<Dictionary<string, object>>(line);
        switch (m["kind"] as string) {
            case "local":
                Uri item;
                if (Uri.TryCreate(m["url"] as string, UriKind.Absolute, out item) &&
                    item.IsFile && !item.IsUnc && File.Exists(item.LocalPath)) {
                    localVideo = item;
                    web.Navigate(item.AbsoluteUri);
                } else Send(new { kind = "failed" });
                break;
            case "open":
                var url = m["url"] as string;
                if (Allowed(url)) web.Navigate(url);
                else Send(new { kind = "failed" });
                break;
            case "apply":
                double at = Convert.ToDouble(m["at"]), rate = Convert.ToDouble(m["rate"]);
                if (at >= 0 && at <= 31536000 && rate >= 0.25 && rate <= 4)
                    pending = json.Serialize(new { at, rate, playing = (bool)m["playing"] });
                Sample();
                break;
            case "resize":
                Resize();
                controller.NotifyParentWindowPositionChanged();
                break;
            case "close": Quit(); return;
        }
    }

    async Task<Dictionary<string, object>> Read(CoreWebView2Frame frame, string action) {
        try {
            var js = script.Replace("__PLAYBACK__", action ?? "null");
            var value = await (frame == null ? web.ExecuteScriptAsync(js) : frame.ExecuteScriptAsync(js));
            if (value == null || value.Length > 1024) return null;
            return json.Deserialize<Dictionary<string, object>>(value);
        } catch (Exception) { return null; } // A frame disappeared or was navigating.
    }

    int scans;
    async void Sample() {
        if (sampling || exiting || !Allowed(web.Source)) return;
        sampling = true;
        int version = generation;
        try {
            var action = pending;
            pending = null;
            var best = found ? await Read(selected, action) : null;
            // Keep polling only the selected player. Occasionally check for a larger/new one.
            if (best == null || (action == null && ++scans % 15 == 0)) {
                var candidates = new List<CoreWebView2Frame>(frames);
                candidates.Insert(0, null);
                double score = -1;
                CoreWebView2Frame chosen = null;
                foreach (var frame in candidates) {
                    if (version != generation || exiting) return;
                    var sample = await Read(frame, null);
                    if (sample == null || !sample.ContainsKey("score")) continue;
                    double n = Convert.ToDouble(sample["score"]);
                    if (n > score) { chosen = frame; score = n; best = sample; }
                }
                if (version != generation || exiting) return;
                selected = chosen;
                if (best != null && action != null) best = await Read(chosen, action);
            }
            if (version != generation || exiting) return;
            if (best != null) Send(new { kind = "sample", media = best });
            else if (found) Send(new { kind = "missing" });
            found = best != null;
        } catch (Exception) { found = false; }
        finally { sampling = false; }
    }
}
