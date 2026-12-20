// BsoGI 桌面分身：WinForms AxHost 壳（建立 RDP 子会话）
// 编译（.NET Framework 4.x 自带 csc，无需 VS）：
//   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe ^
//       /out:RdpCloneHost.exe /r:System.Windows.Forms.dll /r:System.Drawing.dll RdpCloneHost.cs
// 用法：RdpCloneHost.exe --log <日志文件> [--width 1280] [--height 720] [--hold 120] [--wait 30]
//   --hold 秒后自动关（默认 120）；--log 逐行写状态（Connected / childSessionId）。
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace BsoGI.DesktopClone
{
    [ComImport]
    [Guid("302D8188-0052-4807-806A-362B628F9AC5")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMsRdpExtendedSettings
    {
        void set_Property([MarshalAs(UnmanagedType.BStr)] string propertyName,
                          [MarshalAs(UnmanagedType.Struct)] ref object value);
        [return: MarshalAs(UnmanagedType.Struct)]
        object get_Property([MarshalAs(UnmanagedType.BStr)] string propertyName);
    }

    [ComImport]
    [Guid("2F079C4C-87B2-4AFD-97AB-20CDB43038AE")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMsRdpClientNonScriptable
    {
        void put_ClearTextPassword([MarshalAs(UnmanagedType.BStr)] string value);
    }

    [ComImport]
    [Guid("B196B284-BAB4-101A-B69C-00AA00341D07")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IConnectionPointContainer
    {
        [PreserveSig]
        int EnumConnectionPoints(out IntPtr ppEnum);
        [PreserveSig]
        int FindConnectionPoint(ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out IConnectionPoint ppCP);
    }

    [ComImport]
    [Guid("B196B286-BAB4-101A-B69C-00AA00341D07")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IConnectionPoint
    {
        [PreserveSig]
        int GetConnectionInterface(out Guid piid);
        [PreserveSig]
        int GetConnectionPointContainer([MarshalAs(UnmanagedType.Interface)] out IConnectionPointContainer ppCPC);
        [PreserveSig]
        int Advise([MarshalAs(UnmanagedType.Interface)] object pUnkSink, out int pdwCookie);
        [PreserveSig]
        int Unadvise(int dwCookie);
    }

    [ComImport]
    [Guid("336D5562-EFA8-482E-8CB3-C5C0FC7A7DB6")]
    [InterfaceType(ComInterfaceType.InterfaceIsIDispatch)]
    internal interface IMsTscAxEvents
    {
        [DispId(1)] void OnConnecting();
        [DispId(2)] void OnConnected();
        [DispId(3)] void OnLoginComplete();
        [DispId(4)] void OnDisconnected([In] int disconnectReason);
        [DispId(10)] void OnFatalError([In] int errorCode);
        [DispId(11)] void OnWarning([In] int warningCode);
        [DispId(18)] void OnAuthenticationWarningDisplayed();
        [DispId(19)] void OnAuthenticationWarningDismissed();
        [DispId(22)] void OnLogonError([In] int errorCode);
        [DispId(33)] void OnAutoReconnected();
    }

    [ComVisible(true)]
    [ClassInterface(ClassInterfaceType.None)]
    public sealed class RdpEventSink : IMsTscAxEvents
    {
        public void OnConnecting() { Program.LogEv("OnConnecting"); }
        public void OnConnected() { Program.LogEv("OnConnected"); }
        public void OnLoginComplete() { Program.LogEv("OnLoginComplete"); }
        public void OnDisconnected(int disconnectReason) { Program.LogEv("OnDisconnected reason={0}", disconnectReason); }
        public void OnFatalError(int errorCode) { Program.LogEv("OnFatalError code={0}", errorCode); }
        public void OnWarning(int warningCode) { Program.LogEv("OnWarning code={0}", warningCode); }
        public void OnAuthenticationWarningDisplayed() { Program.LogEv("OnAuthenticationWarningDisplayed"); }
        public void OnAuthenticationWarningDismissed() { Program.LogEv("OnAuthenticationWarningDismissed"); }
        public void OnLogonError(int errorCode) { Program.LogEv("OnLogonError code={0}", errorCode); }
        public void OnAutoReconnected() { Program.LogEv("OnAutoReconnected"); }
    }

    internal static class Native
    {
        [DllImport("wtsapi32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool WTSIsChildSessionsEnabled([MarshalAs(UnmanagedType.Bool)] out bool enabled);

        [DllImport("wtsapi32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool WTSGetChildSessionId(out uint sessionId);
    }

    // Windows 自带的非脚本化 RDP ActiveX 控件（MsRdpClient10）
    public sealed class RdpHost : AxHost
    {
        public RdpHost() : base("A0C63C30-F08D-4AB4-907C-34905D770C7D") { }

        public object GetOcxInstance()
        {
            return GetOcx();
        }
    }

    internal static class Program
    {
        static readonly object Sync = new object();
        static StreamWriter _log;

        static void Log(string fmt, params object[] args)
        {
            string line = DateTime.Now.ToString("HH:mm:ss.fff") + " " +
                          (args.Length > 0 ? string.Format(fmt, args) : fmt);
            lock (Sync)
            {
                try
                {
                    if (_log != null) { _log.WriteLine(line); _log.Flush(); }
                }
                catch { }
            }
        }

        public static void LogEv(string fmt, params object[] args)
        {
            Log("EVENT " + fmt, args);
        }

        static object GetProp(object target, string name)
        {
            return target.GetType().InvokeMember(name, BindingFlags.GetProperty, null, target, null);
        }

        static void SetProp(object target, string name, object value)
        {
            target.GetType().InvokeMember(name, BindingFlags.SetProperty, null, target, new object[] { value });
        }

        static object Call(object target, string name, params object[] args)
        {
            return target.GetType().InvokeMember(name, BindingFlags.InvokeMethod, null, target,
                args == null ? new object[0] : args);
        }

        [STAThread]
        static int Main(string[] argv)
        {
            int width = 1280, height = 720, holdSec = 120;
            string logPath = null;
            string userName = null, password = null;
            for (int i = 0; i < argv.Length; i++)
            {
                if (argv[i] == "--log" && i + 1 < argv.Length) logPath = argv[++i];
                else if (argv[i] == "--width" && i + 1 < argv.Length) int.TryParse(argv[++i], out width);
                else if (argv[i] == "--height" && i + 1 < argv.Length) int.TryParse(argv[++i], out height);
                else if (argv[i] == "--hold" && i + 1 < argv.Length) int.TryParse(argv[++i], out holdSec);
                else if (argv[i] == "--user" && i + 1 < argv.Length) userName = argv[++i];
                else if (argv[i] == "--password" && i + 1 < argv.Length) password = argv[++i];
            }
            if (width < 200) width = 200;
            if (height < 200) height = 200;
            try
            {
                if (!string.IsNullOrEmpty(logPath))
                    _log = new StreamWriter(logPath, false, System.Text.Encoding.UTF8);
            }
            catch { }

            Log("start pid={0} width={1} height={2} hold={3}", System.Diagnostics.Process.GetCurrentProcess().Id,
                width, height, holdSec);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            Form form = new Form();
            form.Text = "BsoGI 桌面分身";
            form.StartPosition = FormStartPosition.CenterScreen;
            form.ClientSize = new System.Drawing.Size(width, height);
            RdpHost rdp = new RdpHost();
            rdp.Dock = DockStyle.Fill;
            form.Controls.Add(rdp);

            Timer timer = new Timer();
            timer.Interval = 500;
            DateTime started = DateTime.Now;
            bool connectedLogged = false;
            bool readyLogged = false;
            bool connectCalled = false;

            EventHandler onTick = delegate
            {
                try
                {
                    object ocx = rdp.GetOcxInstance();
                    if (ocx == null) { Log("tick ocx=null"); return; }
                    int conn = Convert.ToInt32(GetProp(ocx, "Connected"));
                    bool childEnabled = false;
                    Native.WTSIsChildSessionsEnabled(out childEnabled);
                    uint sid = 0xFFFFFFFF;
                    bool okSid = Native.WTSGetChildSessionId(out sid);
                    string sidText = (okSid && sid != 0xFFFFFFFF) ? sid.ToString() : "none";
                    Log("tick Connected={0} childSessionsEnabled={1} childSessionId={2} elapsed={3:F1}",
                        conn, childEnabled, sidText, (DateTime.Now - started).TotalSeconds);
                    if (conn == 1 && !connectedLogged) { connectedLogged = true; Log("CONNECTED"); }
                    if (conn == 1 && sidText != "none" && !readyLogged)
                    {
                        readyLogged = true;
                        Log("CHILD_SESSION_READY id={0}", sidText);
                    }
                    if ((DateTime.Now - started).TotalSeconds > holdSec)
                    {
                        Log("hold elapsed, closing");
                        timer.Stop();
                        form.Close();
                    }
                }
                catch (Exception ex)
                {
                    Log("tick ERR {0}", ex.Message);
                }
            };

            EventHandler onShown = delegate
            {
                try
                {
                    IntPtr h = rdp.Handle;
                    Log("shown handle={0}", h);
                    object ocx = rdp.GetOcxInstance();
                    if (ocx == null) { Log("ocx null after shown"); return; }
                    Log("ocx acquired");
                    SetProp(ocx, "Server", "localhost");
                    SetProp(ocx, "DesktopWidth", width);
                    SetProp(ocx, "DesktopHeight", height);
                    SetProp(ocx, "ColorDepth", 32);
                    try
                    {
                        object adv = GetProp(ocx, "AdvancedSettings7");
                        SetProp(adv, "RDPPort", 3389);
                        SetProp(adv, "EnableCredSspSupport", true);
                        SetProp(adv, "EnableWindowsKey", 1);
                        SetProp(adv, "SmartSizing", true);
                    }
                    catch (Exception ex) { Log("advanced warn {0}", ex.Message); }
                    try
                    {
                        object sec = GetProp(ocx, "SecuredSettings2");
                        SetProp(sec, "KeyboardHookMode", 1);
                    }
                    catch (Exception ex) { Log("secured warn {0}", ex.Message); }
                    try
                    {
                        IMsRdpExtendedSettings ext = (IMsRdpExtendedSettings)ocx;
                        object v1 = true;
                        ext.set_Property("EnableZoom", ref v1);
                        object v2 = true;
                        ext.set_Property("ConnectToChildSession", ref v2);
                        Log("ConnectToChildSession set, readback={0}", ext.get_Property("ConnectToChildSession"));
                    }
                    catch (Exception ex) { Log("extended ERR {0}", ex); }
                    try
                    {
                        IConnectionPointContainer cpc = (IConnectionPointContainer)ocx;
                        Guid evGuid = typeof(IMsTscAxEvents).GUID;
                        IConnectionPoint cp;
                        int hr = cpc.FindConnectionPoint(ref evGuid, out cp);
                        if (hr == 0 && cp != null)
                        {
                            int cookie;
                            int hr2 = cp.Advise(new RdpEventSink(), out cookie);
                            Log("events advised hr={0} cookie={1}", hr2, cookie);
                        }
                        else { Log("events FindConnectionPoint hr={0}", hr); }
                    }
                    catch (Exception ex) { Log("events ERR {0}", ex.Message); }
                    if (!string.IsNullOrEmpty(userName))
                    {
                        try { SetProp(ocx, "UserName", userName); Log("UserName set: {0}", userName); }
                        catch (Exception ex) { Log("UserName ERR {0}", ex.Message); }
                    }
                    if (!string.IsNullOrEmpty(password))
                    {
                        try
                        {
                            IMsRdpClientNonScriptable ns = (IMsRdpClientNonScriptable)ocx;
                            ns.put_ClearTextPassword(password);
                            Log("ClearTextPassword set");
                        }
                        catch (Exception ex) { Log("password ERR {0}", ex.Message); }
                    }
                    Call(ocx, "Connect");
                    connectCalled = true;
                    Log("Connect called");
                    timer.Start();
                }
                catch (Exception ex)
                {
                    Log("setup ERR {0}", ex);
                }
            };

            form.Shown += onShown;
            timer.Tick += onTick;
            Application.Run(form);
            Log("exit");
            try { if (_log != null) { _log.Flush(); _log.Close(); } } catch { }
            return 0;
        }
    }
}
