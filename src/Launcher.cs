// MDReader.exe - starts MDReader.ps1 in PowerShell 7 without flashing a console window.
// Kept to C# 5 so the compiler that ships with Windows (.NET Framework 4.8) can build it. See Build.ps1.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("MD Reader")]
[assembly: AssemblyProduct("MD Reader")]
[assembly: AssemblyDescription("Markdown reader")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string dir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            string script = Path.Combine(dir, "MDReader.ps1");
            if (!File.Exists(script))
            {
                return Fail("MDReader.ps1 was not found next to MDReader.exe.\n\nExpected: " + script);
            }

            string pwsh = FindPwsh();
            if (pwsh == null)
            {
                return Fail("MD Reader needs PowerShell 7 (pwsh.exe), which was not found on this PC.");
            }

            StringBuilder cmd = new StringBuilder("-NoLogo -NoProfile -File ");
            cmd.Append(Quote(script));
            if (args.Length > 0 && args[0].Trim().Length > 0)
            {
                string target = args[0].Trim();
                bool web = target.StartsWith("http://", StringComparison.OrdinalIgnoreCase)
                        || target.StartsWith("https://", StringComparison.OrdinalIgnoreCase);
                // A web address goes through as it is. A path is resolved here, so a relative one is
                // taken from the caller's folder, not ours.
                cmd.Append(" -Path ").Append(Quote(web ? target : Path.GetFullPath(target)));
            }

            ProcessStartInfo psi = new ProcessStartInfo(pwsh, cmd.ToString());
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WorkingDirectory = dir;
            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            return Fail(ex.Message);
        }
    }

    private static string FindPwsh()
    {
        string[] roots =
        {
            Environment.GetEnvironmentVariable("ProgramW6432"),
            Environment.GetEnvironmentVariable("ProgramFiles")
        };
        foreach (string root in roots)
        {
            if (string.IsNullOrEmpty(root)) continue;
            string candidate = Path.Combine(root, @"PowerShell\7\pwsh.exe");
            if (File.Exists(candidate)) return candidate;
        }

        string path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string part in path.Split(';'))
        {
            if (part.Trim().Length == 0) continue;
            try
            {
                string candidate = Path.Combine(part.Trim(), "pwsh.exe");
                if (File.Exists(candidate)) return candidate;
            }
            catch (ArgumentException) { }
        }
        return null;
    }

    // Windows paths cannot contain quotes, and a web address has them encoded as %22; only a trailing
    // backslash needs care.
    private static string Quote(string value)
    {
        string v = value.Replace("\"", "");
        if (v.EndsWith("\\")) v += "\\";
        return "\"" + v + "\"";
    }

    private static int Fail(string message)
    {
        MessageBox.Show(message, "MD Reader", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
