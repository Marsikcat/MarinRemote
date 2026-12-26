// Isolated Windows process-loopback adapter. Output is always PCM16, stereo, 48 kHz.
// Only the local host selects PIDs. Never open an endpoint or a microphone here.
using System;
using System.IO;
using System.Diagnostics;
using System.Threading;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

[StructLayout(LayoutKind.Sequential, Pack=2)]
public struct Pcm {
    public ushort type, channels;
    public uint rate, bytesPerSecond;
    public ushort align, bits, extra;
}

[ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface AudioClient {
    void Initialize(uint mode, uint flags, long duration, long period, ref Pcm format, IntPtr guid);
    void GetBufferSize(out uint frames);
    void GetStreamLatency(out long latency);
    void GetCurrentPadding(out uint padding);
    void IsFormatSupported();
    void GetMixFormat();
    void GetDevicePeriod();
    void Start();
    void Stop();
    void Reset();
    void SetEventHandle(IntPtr handle);
    void GetService(ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
}

[ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface CaptureClient {
    void GetBuffer(out IntPtr data, out uint frames, out uint flags, IntPtr deviceTime, IntPtr qpc);
    void ReleaseBuffer(uint frames);
    void GetNextPacketSize(out uint frames);
}

[ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface Operation {
    void GetActivateResult(out int result, [MarshalAs(UnmanagedType.IUnknown)] out object client);
}
[ComVisible(true), Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface Completion {
    [PreserveSig] int ActivateCompleted(Operation operation);
}
[ComVisible(true), Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface Agile {}
[ComVisible(true), ClassInterface(ClassInterfaceType.None)]
public sealed class Activation : Completion, Agile {
    [StructLayout(LayoutKind.Explicit, Size=24)]
    struct Blob {
        [FieldOffset(0)] public ushort type;
        [FieldOffset(8)] public int length;
        [FieldOffset(16)] public IntPtr pointer;
    }
    [DllImport("Mmdevapi.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int ActivateAudioInterfaceAsync(string path, ref Guid iid, ref Blob parameters,
                                                  Completion callback, out Operation pending);
    readonly ManualResetEvent ready = new ManualResetEvent(false);
    object client;
    int status;
    public int ActivateCompleted(Operation operation) {
        try { operation.GetActivateResult(out status, out client); }
        catch (Exception ex) { status = ex.HResult; }
        finally { ready.Set(); }
        return 0;
    }
    internal AudioClient Open(int pid) {
        // VT_BLOB, AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, INCLUDE_TARGET_PROCESS_TREE.
        Blob args = new Blob {type=65, length=12, pointer=Marshal.AllocCoTaskMem(12)};
        try {
            Marshal.Copy(new int[] {1, pid, 0}, 0, args.pointer, 3);
            Guid iid = typeof(AudioClient).GUID;
            Operation pending;
            Marshal.ThrowExceptionForHR(ActivateAudioInterfaceAsync(
                @"VAD\Process_Loopback", ref iid, ref args, this, out pending));
            if (!ready.WaitOne(5000)) throw new TimeoutException();
            GC.KeepAlive(pending);
            Marshal.ThrowExceptionForHR(status);
            return (AudioClient)client;
        } finally { Marshal.FreeCoTaskMem(args.pointer); }
    }
}

sealed class Source : IDisposable {
    readonly Process process;
    readonly AudioClient client;
    readonly CaptureClient capture;
    readonly AutoResetEvent signal = new AutoResetEvent(false);
    readonly short[] ring = new short[1920 * 5];
    int head, length;
    public bool Ended { get { return process.HasExited; } }
    public Source(int pid, long created) {
        process = Process.GetProcessById(pid);
        if (process.SessionId != Process.GetCurrentProcess().SessionId ||
            process.StartTime.ToUniversalTime().ToFileTimeUtc() != created || Ended)
            throw new InvalidOperationException("Source no longer exists");
        client = new Activation().Open(pid);
        if (Ended) throw new InvalidOperationException("Source closed during activation");
        var pcm = new Pcm {type=1, channels=2, rate=48000, bytesPerSecond=192000, align=4, bits=16};
        client.Initialize(0, 0x80060000, 0, 0, ref pcm, IntPtr.Zero);
        client.SetEventHandle(signal.SafeWaitHandle.DangerousGetHandle());
        Guid iid = typeof(CaptureClient).GUID;
        object service;
        client.GetService(ref iid, out service);
        capture = (CaptureClient)service;
        client.Start();
    }
    public void Read() {
        for (int batch=0; batch<20; batch++) {
            uint n, flags;
            capture.GetNextPacketSize(out n);
            if (n == 0) return;
            IntPtr ptr;
            capture.GetBuffer(out ptr, out n, out flags, IntPtr.Zero, IntPtr.Zero);
            try {
                int count = checked((int)n*2);
                bool silent = (flags & 2) != 0;
                if (count > ring.Length) {
                    if (!silent) ptr = IntPtr.Add(ptr, (count-ring.Length)*2);
                    count = ring.Length;
                }
                if (count+length > ring.Length) {
                    head = (head + count + length - ring.Length) % ring.Length;
                    length = ring.Length-count;
                }
                int at = (head+length)%ring.Length, first = Math.Min(ring.Length-at,count);
                if (silent) {
                    Array.Clear(ring,at,first);
                    Array.Clear(ring,0,count-first);
                } else {
                    Marshal.Copy(ptr,ring,at,first);
                    if (first<count) Marshal.Copy(IntPtr.Add(ptr,first*2),ring,0,count-first);
                }
                length += count;
            } finally { capture.ReleaseBuffer(n); }
        }
    }
    public void Mix(int[] output) {
        int n = Math.Min(length,output.Length);
        for (int i=0; i<n; i++) output[i] += ring[(head+i)%ring.Length];
        length -= n;
        head = (head+n)%ring.Length;
    }
    public void Dispose() {
        try { client.Stop(); } catch (COMException) {}
        Marshal.ReleaseComObject(capture);
        Marshal.ReleaseComObject(client);
        signal.Dispose();
        process.Dispose();
    }
}

static class MarinAudio {
    static volatile bool done;
    [MTAThread]
    static int Main(string[] args) {
        var sources = new List<Source>();
        try {
            if (args.Length == 1 && args[0] == "--list") return Applications.List();
            if (args.Length < 1 || args.Length > 4) return 2;
            var input = Console.OpenStandardInput();
            var reader = new Thread(delegate() { try { input.ReadByte(); } finally { done = true; } });
            reader.IsBackground=true;
            reader.Start();
            foreach (var arg in args) {
                var parts=arg.Split(':');
                sources.Add(new Source(int.Parse(parts[0]),long.Parse(parts[1])));
            }
            var output=Console.OpenStandardOutput();
            var clock=Stopwatch.StartNew();
            int[] mixed=new int[1920];
            byte[] pcm=new byte[3840];
            long next=30;
            while (!done) {
                foreach (var source in sources) {
                    if (source.Ended) return 3;
                    source.Read();
                }
                long now=clock.ElapsedMilliseconds;
                if (now<next) { Thread.Sleep(4); continue; }
                next = Math.Max(next+20,now+1);
                Array.Clear(mixed,0,mixed.Length);
                foreach (var source in sources) source.Mix(mixed);
                for (int j=0; j<mixed.Length; j++) {
                    int sample=Math.Max(-32768,Math.Min(32767,mixed[j]));
                    pcm[j*2]=(byte)sample;
                    pcm[j*2+1]=(byte)(sample>>8);
                }
                output.Write(pcm,0,pcm.Length);
            }
            return 0;
        } catch (Exception ex) {
            Console.Error.WriteLine("{0} 0x{1:X8}", ex.GetType().Name,ex.HResult);
            return 1;
        } finally {
            foreach (var source in sources) source.Dispose();
        }
    }
}
