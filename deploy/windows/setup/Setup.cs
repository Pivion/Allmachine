// The Windows installer of the Allmachine client, and its uninstaller.
//
// A small program for the .NET Framework that every Windows 10 and 11 has.
// Published on its own it installs nothing: the dashboard appends the Windows
// runtime, its own client files and a description of both when somebody
// downloads the installer (allmachine/windows_setup.py), so that one file
// needs no Python, no internet and no question about which server is meant.
//
//   [this program][runtime.zip][client.zip][description][its length][mark]
//
// It installs for one user, without administrator rights, to the same places
// as the PowerShell command in allmachine/download.py. Keep the two alike.
//
// Written for the compiler that comes with Windows, which knows C# 5.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Allmachine Setup")]
[assembly: AssemblyProduct("Allmachine")]
[assembly: AssemblyDescription("Installs the Allmachine client for one user")]
[assembly: AssemblyVersion("1.0.0.0")]

/// <summary>A stretch of a file, as a stream of its own.</summary>
sealed class Part : Stream {
    readonly FileStream file; readonly long start, length; long at;
    public Part(string path, long start, long length) {
        file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        this.start = start; this.length = length;
    }
    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return length; } }
    public override long Position { get { return at; } set { at = value; } }
    public override int Read(byte[] buffer, int offset, int count) {
        if (at >= length) return 0;
        file.Position = start + at;
        int got = file.Read(buffer, offset, (int)Math.Min(count, length - at));
        at += got;
        return got;
    }
    public override long Seek(long offset, SeekOrigin origin) {
        at = origin == SeekOrigin.Begin ? offset : origin == SeekOrigin.Current ? at + offset : length + offset;
        return at;
    }
    public override void Flush() { }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    protected override void Dispose(bool disposing) { if (disposing) file.Dispose(); base.Dispose(disposing); }
}

/// <summary>What the dashboard appended to this program.</summary>
sealed class Package {
    const string Mark = "ALLMSET1";
    public string Server = "", Version = "", RuntimeSha = "", ClientSha = "", Path;
    public long Program, RuntimeSize, ClientSize;

    /// <summary>Null for the bare program, as the uninstaller is.</summary>
    public static Package Read(string path) {
        using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
            if (file.Length < 12) return null;
            byte[] tail = Take(file, file.Length - 12, 12);
            if (Encoding.ASCII.GetString(tail, 4, 8) != Mark) return null;
            int size = BitConverter.ToInt32(tail, 0);
            if (size < 2 || size > 65536 || size > file.Length - 12) throw new InvalidDataException("This installer is damaged. Download it again.");
            long at = file.Length - 12 - size;
            var said = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(Take(file, at, size)));
            var made = new Package {
                Path = path, Server = (string)said["server"], Version = (string)said["version"],
                RuntimeSha = (string)said["runtime_sha256"], ClientSha = (string)said["client_sha256"],
                RuntimeSize = Convert.ToInt64(said["runtime_size"]), ClientSize = Convert.ToInt64(said["client_size"])
            };
            made.Program = at - made.ClientSize - made.RuntimeSize;
            if (made.RuntimeSize < 1 || made.ClientSize < 1 || made.Program < 1) throw new InvalidDataException("This installer is damaged. Download it again.");
            return made;
        }
    }
    static byte[] Take(FileStream file, long at, int count) {
        var data = new byte[count]; int got = 0;
        file.Position = at;
        while (got < count) {
            int n = file.Read(data, got, count - got);
            if (n == 0) throw new EndOfStreamException();
            got += n;
        }
        return data;
    }
    public Part Runtime() { return new Part(Path, Program, RuntimeSize); }
    public Part Client() { return new Part(Path, Program + RuntimeSize, ClientSize); }
}

static class Installation {
    public static readonly string App = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Allmachine");
    public static readonly string Config = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "Allmachine");
    static readonly string Venv = Path.Combine(App, "venv");
    static readonly string Python = Path.Combine(Venv, @"Scripts\python.exe");
    static readonly string Windowed = Path.Combine(Venv, @"Scripts\pythonw.exe");
    static readonly string Run = Path.Combine(App, "run.py");
    static readonly string Uninstaller = Path.Combine(App, "uninstall.exe");
    static readonly string Shortcut = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Allmachine.lnk");
    // A folder Windows already searches for commands, in this user's profile.
    static readonly string Command = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Microsoft\WindowsApps\allmachine.cmd");
    // The archive has more, for Linux.
    static readonly string[] Client = { "allmachine", "site.json", "run.py", "LICENSE" };
    const string Entry = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Allmachine";
    const string AtSignIn = @"Software\Microsoft\Windows\CurrentVersion\Run";

    /// <summary>The client's processes. Its programs run from its own folder and from nowhere else.</summary>
    static List<Process> Running() {
        var found = new List<Process>();
        foreach (string name in new[] { "pythonw", "python" })
            foreach (Process one in Process.GetProcessesByName(name)) {
                try {
                    if (one.MainModule.FileName.StartsWith(Venv + "\\", StringComparison.OrdinalIgnoreCase)) found.Add(one);
                } catch (Exception) { }  // Another user's, or gone meanwhile.
            }
        return found;
    }
    public static bool IsRunning() { return Running().Count > 0; }

    /// <summary>Ask the client to quit, which disconnects its folders in order, and wait for it.</summary>
    public static void Quit() {
        if (!IsRunning()) return;
        if (File.Exists(Python) && File.Exists(Run))
            using (Process asked = Process.Start(new ProcessStartInfo(Python, Quote(Run) + " quit") { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = App }))
                asked.WaitForExit(60000);
        for (int i = 0; i < 120 && IsRunning(); i++) Thread.Sleep(250);
        if (IsRunning()) throw new InvalidOperationException("Allmachine is still running. Quit it from its tray icon, then try again.");
    }

    static string Quote(string value) { return "\"" + value + "\""; }

    static void Check(Stream data, string want) {
        using (var sha = SHA256.Create())
            if (BitConverter.ToString(sha.ComputeHash(data)).Replace("-", "").ToLowerInvariant() != want)
                throw new InvalidDataException("This installer is damaged. Download it again.");
        data.Position = 0;
    }

    /// <summary>Unpack what lies in one folder of a zip, or of that only the names wanted.</summary>
    static void Unpack(Stream data, string folder, string inside, string[] wanted, Action<double> progress) {
        string root = Path.GetFullPath(folder) + "\\";
        using (var zip = new ZipArchive(data, ZipArchiveMode.Read)) {
            int done = 0;
            foreach (ZipArchiveEntry one in zip.Entries) {
                progress((double)done++ / zip.Entries.Count);
                string name = one.FullName.Replace('/', '\\');
                if (!name.StartsWith(inside, StringComparison.Ordinal) || name.EndsWith("\\")) continue;
                name = name.Substring(inside.Length);
                if (wanted != null && Array.IndexOf(wanted, name.Split('\\')[0]) < 0) continue;
                string target = Path.GetFullPath(root + name);
                if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("Unexpected file in the installer.");
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                // Beside it first, so that an interruption leaves no half file.
                one.ExtractToFile(target + ".new", true);
                File.Delete(target);
                File.Move(target + ".new", target);
            }
        }
    }

    static void Remove(string folder) {
        // A virus scanner can hold a file it has just seen for a moment.
        for (int i = 0; Directory.Exists(folder); i++) {
            try { Directory.Delete(folder, true); }
            catch (IOException) { if (i > 20) throw; Thread.Sleep(250); }
            catch (UnauthorizedAccessException) { if (i > 20) throw; Thread.Sleep(250); }
        }
    }

    static void Move(string from, string to) {
        for (int i = 0; ; i++) {
            try { Directory.Move(from, to); return; }
            catch (IOException) { if (i > 20) throw; Thread.Sleep(250); }
            catch (UnauthorizedAccessException) { if (i > 20) throw; Thread.Sleep(250); }
        }
    }

    public static void Install(Package package, Action<string, double> say) {
        say("Checking the download", 0);
        using (Part data = package.Runtime()) Check(data, package.RuntimeSha);
        using (Part data = package.Client()) Check(data, package.ClientSha);
        say("Closing the running client", 0.15);
        Quit();
        Directory.CreateDirectory(App);
        string mark = Path.Combine(Venv, "runtime.txt"), fresh = Path.Combine(App, "venv.new"), old = Path.Combine(App, "venv.old");
        // Left by an installation that was cut off between its two moves.
        if (!Directory.Exists(Venv) && Directory.Exists(old)) Move(old, Venv);
        bool same = File.Exists(Python) && File.Exists(Windowed) && File.Exists(mark) && File.ReadAllText(mark).Trim() == package.RuntimeSha;
        if (!same) {
            Remove(fresh);
            Remove(old);
            using (Part data = package.Runtime())
                Unpack(data, Path.Combine(fresh, "Scripts"), "", null, part => say("Unpacking", 0.2 + 0.65 * part));
            if (!File.Exists(Path.Combine(fresh, @"Scripts\python.exe"))) throw new InvalidDataException("This installer is damaged. Download it again.");
            File.WriteAllText(Path.Combine(fresh, "runtime.txt"), package.RuntimeSha + "\r\n", Encoding.ASCII);
            if (Directory.Exists(Venv)) Move(Venv, old);
            try { Move(fresh, Venv); }
            catch (Exception) { if (Directory.Exists(old)) Move(old, Venv); throw; }
            try { Remove(old); } catch (Exception) { }  // The next installation clears it.
        }
        say("Installing the client", 0.88);
        using (Part data = package.Client()) Unpack(data, App, "Allmachine\\", Client, part => { });
        say("Adding it to the Start menu", 0.95);
        using (var from = new Part(package.Path, 0, package.Program))
        using (var to = new FileStream(Uninstaller, FileMode.Create)) from.CopyTo(to);
        Link();
        if (Directory.Exists(Path.GetDirectoryName(Command)))
            File.WriteAllText(Command, "@" + Quote(Python) + " " + Quote(Run) + " %*\r\n", Encoding.Default);
        using (RegistryKey key = Registry.CurrentUser.CreateSubKey(Entry)) {
            // No version: the client updates itself, and this would stay behind.
            key.SetValue("DisplayName", "Allmachine");
            key.SetValue("Publisher", "Allmachine");
            key.SetValue("DisplayIcon", Uninstaller);
            key.SetValue("InstallLocation", App);
            key.SetValue("UninstallString", Quote(Uninstaller) + " /uninstall");
            key.SetValue("QuietUninstallString", Quote(Uninstaller) + " /uninstall /quiet");
            key.SetValue("EstimatedSize", 120000, RegistryValueKind.DWord);
            key.SetValue("NoModify", 1, RegistryValueKind.DWord);
            key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
        }
        say("Installed", 1);
    }

    static void Link() {
        Type type = Type.GetTypeFromProgID("WScript.Shell");
        object shell = Activator.CreateInstance(type);
        object link = type.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { Shortcut });
        Action<string, object> set = (name, value) => link.GetType().InvokeMember(name, BindingFlags.SetProperty, null, link, new[] { value });
        set("TargetPath", Windowed);
        set("Arguments", Quote(Run));
        set("WorkingDirectory", App);
        set("Description", "Allmachine");
        set("IconLocation", Uninstaller + ",0");
        link.GetType().InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
    }

    public static void Start() {
        Process.Start(new ProcessStartInfo(Windowed, Quote(Run)) { UseShellExecute = false, WorkingDirectory = App });
    }

    public static void Uninstall(bool settings, Action<string, double> say) {
        say("Closing the running client", 0.1);
        Quit();
        say("Removing", 0.4);
        File.Delete(Shortcut);
        File.Delete(Command);
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(AtSignIn, true))
            if (key != null) key.DeleteValue("Allmachine", false);
        // By name, and never the folder whole: what else lies there is not ours.
        foreach (string name in new[] { "allmachine", "venv", "venv.new", "venv.old", "state" }) Remove(Path.Combine(App, name));
        foreach (string name in new[] { "run.py", "site.json", "LICENSE", "uninstall.exe" }) File.Delete(Path.Combine(App, name));
        if (Directory.Exists(App) && Directory.GetFileSystemEntries(App).Length == 0) Directory.Delete(App);
        if (settings) Remove(Config);
        Registry.CurrentUser.DeleteSubKeyTree(Entry, false);
        say("Allmachine was removed", 1);
    }
}

sealed class Window : Form {
    readonly Label title = new Label(), text = new Label(), status = new Label();
    readonly ProgressBar bar = new ProgressBar();
    readonly CheckBox settings = new CheckBox();
    readonly Button go = new Button(), cancel = new Button();
    readonly Package package;
    bool busy, done;
    public bool Worked;

    public Window(Package package) {
        this.package = package;
        bool install = package != null;
        Font = new Font("Segoe UI", 9.5f);
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Text = install ? "Allmachine Setup" : "Remove Allmachine";
        ClientSize = new Size(470, 262);
        BackColor = Color.White;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }
        var logo = new PictureBox { Bounds = new Rectangle(24, 22, 48, 48), SizeMode = PictureBoxSizeMode.Zoom };
        try { logo.Image = new Icon(Icon, 48, 48).ToBitmap(); } catch (Exception) { }
        title.SetBounds(86, 28, 360, 36);
        title.Font = new Font("Segoe UI Semibold", 15f);
        title.Text = install ? "Install Allmachine" : "Remove Allmachine";
        text.SetBounds(24, 86, 422, 66);
        text.Text = install
            ? "Your server: " + package.Server + "\n\nInstalls client " + package.Version + " for the user " + Environment.UserName + ". No administrator rights are needed."
            : "Removes the client from this PC for " + Environment.UserName + ". Files in shared and connected folders stay as they are.";
        settings.SetBounds(24, 150, 422, 26);
        settings.Text = "Also delete the settings and this PC's registration";
        settings.Visible = !install;
        status.SetBounds(24, 156, 422, 40);
        bar.SetBounds(24, 198, 422, 8);
        bar.Maximum = 1000;
        bar.Visible = false;
        go.SetBounds(236, 218, 100, 30);
        go.Text = install ? "Install" : "Remove";
        cancel.SetBounds(346, 218, 100, 30);
        cancel.Text = "Cancel";
        Controls.AddRange(new Control[] { logo, title, text, settings, status, bar, go, cancel });
        AcceptButton = go;
        CancelButton = cancel;
        go.Click += delegate { Begin(); };
        cancel.Click += delegate { Close(); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) { e.Cancel = busy; };
    }

    void Begin() {
        if (done) { Close(); return; }
        if (Installation.IsRunning() && MessageBox.Show(this, "Allmachine is running. Quit it and continue?\n\nIts connected folders, terminal and running commands end.", Text, MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
        busy = bar.Visible = true;
        go.Enabled = cancel.Enabled = settings.Visible = false;
        status.ForeColor = SystemColors.ControlText;
        bool forget = settings.Checked;
        new Thread(delegate() {
            string wrong = null;
            Action<string, double> say = (what, part) => Tell(delegate { status.Text = what + (part < 1 ? "…" : "."); bar.Value = (int)(1000 * part); });
            try {
                if (package != null) { Installation.Install(package, say); Installation.Start(); }
                else Installation.Uninstall(forget, say);
            } catch (Exception exc) { wrong = exc.Message; }
            Tell(delegate { Finish(wrong); });
        }) { IsBackground = true }.Start();
    }

    void Tell(MethodInvoker what) { BeginInvoke(what); }

    void Finish(string wrong) {
        busy = false;
        cancel.Enabled = go.Enabled = true;
        if (wrong != null) {
            bar.Visible = false;
            settings.Visible = false;
            status.ForeColor = Color.Firebrick;
            status.Text = wrong;
            go.Text = "Try again";
            return;
        }
        Worked = done = true;
        cancel.Visible = false;
        go.SetBounds(cancel.Left, cancel.Top, cancel.Width, cancel.Height);
        go.Text = "Close";
        if (package != null) status.Text = "Installed and started."
            + (File.Exists(Path.Combine(Installation.Config, "machine.json")) ? "" : " Sign in, and register this PC under Preferences → Registration.");
    }
}

static class Program {
    [STAThread]
    static int Main(string[] args) {
        var asked = new List<string>(args);
        bool quiet = asked.Contains("/quiet"), remove = asked.Contains("/uninstall");
        string self = Assembly.GetExecutingAssembly().Location;
        try {
            if (remove && self.StartsWith(Installation.App + "\\", StringComparison.OrdinalIgnoreCase)) return Elsewhere(self, quiet);
            Package package = remove ? null : Package.Read(self);
            if (package == null && !remove) throw new InvalidOperationException("This is only the first part of the installer. Download it from your dashboard: Clients, Windows.");
            if (quiet) {
                Action<string, double> say = (what, part) => Console.Out.WriteLine(what);
                if (remove) Installation.Uninstall(false, say);
                else { Installation.Install(package, say); Installation.Start(); }
                return 0;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new Window(package)) { Application.Run(window); return window.Worked ? 0 : 1; }
        } catch (Exception exc) {
            if (quiet) Console.Error.WriteLine(exc.Message);
            else MessageBox.Show(exc.Message, "Allmachine", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        } finally {
            if (remove && asked.Contains("/copy")) Forget(self);
        }
    }

    /// <summary>A program cannot delete itself: go on from a copy outside the folder.</summary>
    static int Elsewhere(string self, bool quiet) {
        string copy = Path.Combine(Path.GetTempPath(), "allmachine-uninstall-" + Guid.NewGuid().ToString("N") + ".exe");
        File.Copy(self, copy);
        using (Process next = Process.Start(new ProcessStartInfo(copy, "/uninstall /copy" + (quiet ? " /quiet" : "")) { UseShellExecute = false, WorkingDirectory = Path.GetTempPath() })) { }
        return 0;
    }

    static void Forget(string self) {
        string shell = Path.Combine(Environment.SystemDirectory, "cmd.exe");
        Process.Start(new ProcessStartInfo(shell, "/d /c ping -n 4 127.0.0.1 >nul & del \"" + self + "\"") { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Path.GetTempPath() });
    }
}
