// MDReader.Native.dll - three small Windows calls PowerShell cannot make without compiling at every start.
// MD Reader still runs if this file is missing; it just loses the dark title bar and its own taskbar group.
using System;
using System.Runtime.InteropServices;

namespace MDReader
{
    public static class Native
    {
        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

        [DllImport("shell32.dll")]
        private static extern void SHChangeNotify(int eventId, uint flags, IntPtr item1, IntPtr item2);

        // DWMWA_USE_IMMERSIVE_DARK_MODE
        public static void SetDarkTitleBar(IntPtr hwnd, bool dark)
        {
            int value = dark ? 1 : 0;
            DwmSetWindowAttribute(hwnd, 20, ref value, sizeof(int));
        }

        // Gives the window its own taskbar button instead of grouping under PowerShell.
        public static void SetAppId(string appId)
        {
            SetCurrentProcessExplicitAppUserModelID(appId);
        }

        // SHCNE_ASSOCCHANGED: tells Explorer that file type registrations changed.
        public static void NotifyAssociationsChanged()
        {
            SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
        }
    }
}
