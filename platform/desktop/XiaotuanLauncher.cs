// Small native Windows GUI entry point for the registered desktop.
// Keep the network lifecycle and the single-instance mutex in one launcher.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Windows.Forms;

[assembly: AssemblyTitle("小团")]
[assembly: AssemblyProduct("小团")]
[assembly: AssemblyDescription("小团个人助理")]
[assembly: AssemblyVersion("1.3.1.0")]

static class Xiaotuan {
  [DllImport("shell32.dll",CharSet=CharSet.Unicode)]
  static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

  [STAThread]
  static int Main(string[] args) {
    if (args.Length != 0) return 2;
    try {
      SetCurrentProcessExplicitAppUserModelID("Xiaotuan.PersonalAgent.Windows");
      string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
          "PersonalAgent", "MvpAccess");
      string script = Path.Combine(dir, "Open-Mvp.ps1");
      // Do not accept paths, flags or commands from the shell or the shortcut.
      using (var sha = SHA256.Create())
      using (var file = File.OpenRead(script)) {
        var digest = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "");
        if (digest != "__SCRIPT_DIGEST__") throw new InvalidDataException();
        string ps = Path.Combine(Environment.SystemDirectory,"WindowsPowerShell","v1.0","powershell.exe");
        var start = new ProcessStartInfo(ps, "-NoLogo -NoProfile -NonInteractive -File \"" + script + "\"");
        start.WorkingDirectory = dir;
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.WindowStyle = ProcessWindowStyle.Hidden;
        using (var child = Process.Start(start)) {
          if (child == null) throw new InvalidOperationException();
          // Do not keep a second interactive task around after starting the app.
          if (child.WaitForExit(1200) && child.ExitCode != 0) return child.ExitCode;
        }
      }
      return 0;
    } catch {
      MessageBox.Show("小团启动组件不完整，请检查本机的安装。", "小团", MessageBoxButtons.OK, MessageBoxIcon.Warning);
      return 1;
    }
  }
}
