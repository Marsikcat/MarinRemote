// Local picker inventory. No titles, file paths or other session's processes.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class DeviceEnumerator {}
[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Endpoints {
    void EnumAudioEndpoints(int flow, uint mask, out Devices devices);
}
[ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-C0A3D366A36C"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Devices {
    void GetCount(out int n);
    void Item(int i,out Endpoint endpoint);
}
[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Endpoint {
    void Activate(ref Guid iid, uint ctx, IntPtr args, [MarshalAs(UnmanagedType.IUnknown)] out object value);
}
[ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Sessions {
    void GetAudioSessionControl();
    void GetSimpleAudioVolume();
    void GetSessionEnumerator(out SessionList list);
}
[ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface SessionList {
    void GetCount(out int n);
    void GetSession(int i, [MarshalAs(UnmanagedType.IUnknown)] out object control);
}
[ComImport, Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface Session {
    void GetState(out int state);
    void GetDisplayName(); void SetDisplayName(); void GetIconPath(); void SetIconPath();
    void GetGroupingParam(); void SetGroupingParam(); void Register(); void Unregister();
    void GetSessionIdentifier(); void GetSessionInstanceIdentifier();
    void GetProcessId(out int pid);
}

static class Applications {
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct Entry {
        public uint size,usage;
        public int pid;
        public IntPtr heap;
        public uint module, threads;
        public int parent, priority;
        public uint flags;
        [MarshalAs(UnmanagedType.ByValTStr,SizeConst=260)] public string exe;
    }
    [DllImport("kernel32")] static extern IntPtr CreateToolhelp32Snapshot(uint flags,uint pid);
    [DllImport("kernel32")] static extern bool Process32FirstW(IntPtr snapshot,ref Entry entry);
    [DllImport("kernel32")] static extern bool Process32NextW(IntPtr snapshot,ref Entry entry);
    [DllImport("kernel32")] static extern bool CloseHandle(IntPtr handle);

    static HashSet<int> Playing() {
        var ids = new HashSet<int>();
        try {
            Devices endpoints;
            ((Endpoints)new DeviceEnumerator()).EnumAudioEndpoints(0,1,out endpoints);
            int n;
            endpoints.GetCount(out n);
            for (int i=0;i<n;i++) try {
                Endpoint device;
                endpoints.Item(i,out device);
                Guid iid=typeof(Sessions).GUID;
                object manager;
                device.Activate(ref iid,23,IntPtr.Zero,out manager);
                SessionList sessions;
                ((Sessions)manager).GetSessionEnumerator(out sessions);
                int count;
                sessions.GetCount(out count);
                for (int j=0;j<count;j++) try {
                    object control;
                    sessions.GetSession(j,out control);
                    int state,pid;
                    ((Session)control).GetState(out state);
                    ((Session)control).GetProcessId(out pid);
                    if (state==1 && pid>0) ids.Add(pid);
                } catch (COMException) {}
            } catch (COMException) {}
        } catch (Exception) { /* Devices can disappear. Visible apps are still selectable. */ }
        return ids;
    }

    public static int List() {
        var self=Process.GetCurrentProcess();
        var parents=new Dictionary<int,int>();
        var shot=CreateToolhelp32Snapshot(2,0);
        if (shot!=new IntPtr(-1)) try {
            Entry item=new Entry();
            item.size=(uint)Marshal.SizeOf(typeof(Entry));
            if (Process32FirstW(shot,ref item)) do {
                parents[item.pid]=item.parent;
            } while (Process32NextW(shot,ref item));
        } finally { CloseHandle(shot); }
        var active=Playing();
        var apps=new Dictionary<int,Process>();
        foreach (Process proc in Process.GetProcesses()) try {
            if (proc.SessionId!=self.SessionId || proc.Id==self.Id || proc.Id==parents[self.Id]) continue;
            if (proc.MainWindowHandle==IntPtr.Zero && !active.Contains(proc.Id)) continue;
            if (!proc.HasExited && proc.StartTime.Year>1970) apps[proc.Id]=proc;
        } catch (Exception) {}
        var rows=new List<object>();
        foreach (var kv in apps) try {
            int pid=kv.Key;
            var proc=kv.Value;
            var ancestors=new List<int>();
            for (int p=pid;parents.TryGetValue(p,out p) && p>0 && ancestors.Count<64;) {
                if (ancestors.Contains(p)) break;
                ancestors.Add(p);
            }
            rows.Add(new { pid=pid, created=proc.StartTime.ToUniversalTime().ToFileTimeUtc(),
                           name=proc.ProcessName+".exe", playing=active.Contains(pid), parents=ancestors });
        } catch (Exception) {}
        Console.OutputEncoding=new UTF8Encoding(false);
        Console.WriteLine(new JavaScriptSerializer().Serialize(rows));
        return 0;
    }
}
