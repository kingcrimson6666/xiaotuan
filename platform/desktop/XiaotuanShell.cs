// Inspect only our own window or a supplied shortcut. No window titles or messages are read.
using System;
using System.Runtime.InteropServices;
namespace Xiaotuan {
  [StructLayout(LayoutKind.Sequential, Pack=4)]
  public struct PropertyKey { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Explicit, Size=24)]
  public struct Value { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr ptr; }
  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore {
    void GetCount(out uint count);
    void GetAt(uint i, out PropertyKey key);
    void GetValue(ref PropertyKey key, out Value value);
    void SetValue(ref PropertyKey key, ref Value value);
    void Commit();
  }
  public static class ShellIdentity {
    static Guid iid = typeof(IPropertyStore).GUID;
    [DllImport("shell32.dll",CharSet=CharSet.Unicode, PreserveSig=false)]
    static extern void SHGetPropertyStoreFromParsingName(string path, IntPtr bindContext, uint flags,
      ref Guid riid,[MarshalAs(UnmanagedType.Interface)] out IPropertyStore propertyStore);
    [DllImport("shell32.dll",PreserveSig=false)]
    static extern void SHGetPropertyStoreForWindow(IntPtr hwnd,ref Guid riid,
      [MarshalAs(UnmanagedType.Interface)] out IPropertyStore propertyStore);
    [DllImport("ole32.dll")] static extern int PropVariantClear(ref Value value);
    static PropertyKey Key(uint pid) {
      return new PropertyKey{fmtid=new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid=pid};
    }
    static string Read(IPropertyStore store, uint id) {
      var key=Key(id); var v=new Value();
      try {store.GetValue(ref key,out v);return v.vt==31?Marshal.PtrToStringUni(v.ptr):"";}
      finally {PropVariantClear(ref v); Marshal.ReleaseComObject(store);}
    }
    public static string Window(IntPtr hwnd,uint id) {
      IPropertyStore store;
      SHGetPropertyStoreForWindow(hwnd,ref iid,out store);
      return Read(store,id);
    }
    public static string Shortcut(string path) {
      IPropertyStore store;
      SHGetPropertyStoreFromParsingName(path,IntPtr.Zero,0,ref iid,out store);
      return Read(store,5);
    }
    public static void BrandShortcut(string stagedLink) {
      if(!stagedLink.EndsWith(".lnk",StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("Expected a shortcut");
      IPropertyStore store;
      SHGetPropertyStoreFromParsingName(stagedLink,IntPtr.Zero,2,ref iid,out store);
      var key=Key(5);
      var v=new Value{vt=31,ptr=Marshal.StringToCoTaskMemUni("Xiaotuan.PersonalAgent.Windows")};
      try{store.SetValue(ref key,ref v);store.Commit();}
      finally{PropVariantClear(ref v);Marshal.ReleaseComObject(store);}
    }
    static void Write(IPropertyStore store,uint id,string value) {
      var key=Key(id);
      var v=new Value{vt=31,ptr=Marshal.StringToCoTaskMemUni(value)};
      try {store.SetValue(ref key,ref v);}finally{PropVariantClear(ref v);}
    }
    // Each top-level window has its own Shell property store. Publish the
    // icon and relaunch metadata before the identity that groups its button.
    public static void UpdateRunningIcon(IntPtr hwnd,string icon) {
      if(!System.IO.File.Exists(icon) || !icon.EndsWith(".ico",StringComparison.OrdinalIgnoreCase))
        throw new ArgumentException("Expected the installed Xiaotuan icon");
      string id=Window(hwnd,5);
      if(id!="Xiaotuan.PersonalAgent.Desktop" && id!="Xiaotuan.PersonalAgent.Windows")
        throw new ArgumentException("Not a Xiaotuan desktop window");
      IPropertyStore store;
      SHGetPropertyStoreForWindow(hwnd,ref iid,out store);
      try {
        Write(store,3,icon+",0");
        Write(store,5,"Xiaotuan.PersonalAgent.Windows");
        store.Commit();
      } finally {Marshal.ReleaseComObject(store);}
    }
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]
    static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg, IntPtr w, IntPtr l, uint flags, uint ms, out IntPtr result);
    public static IntPtr GetIcon(IntPtr hwnd,int index) {
      IntPtr result;
      SendMessageTimeout(hwnd,0x7f,(IntPtr)index,IntPtr.Zero,2,1500,out result);
      return result;
    }
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    static extern void SHChangeNotify(uint eventId, uint flags, string item, IntPtr unused);
    public static void Notify(string shortcut){SHChangeNotify(0x2000,5,shortcut,IntPtr.Zero);}
  }
}
