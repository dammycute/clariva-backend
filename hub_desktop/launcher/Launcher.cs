// "Clarriva Hub.exe": the one file the school double-clicks. It starts the hub app with the bundled Python's
// window-less pythonw.exe (so no console can appear) and exits. Built by build-installer.ps1 with the .NET
// compiler that ships with Windows, so the build machine needs no extra tools.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Launcher
{
    [STAThread]
    static int Main()
    {
        string here = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(here, "python", "pythonw.exe");
        string app = Path.Combine(here, "app");
        if (!File.Exists(python) || !Directory.Exists(app))
        {
            MessageBox.Show("Clarriva Hub is not installed correctly.\n\nRun the Clarriva Hub installer again. " +
                            "Your exams and results are kept.", "Clarriva Hub", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 1;
        }
        var start = new ProcessStartInfo(python, "-m hub_desktop.app")
        {
            WorkingDirectory = app,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        Process.Start(start);
        return 0;
    }
}
