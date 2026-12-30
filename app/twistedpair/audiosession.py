"""The app's name and icon in Windows' volume mixer. The sound comes from the
hidden browser (the audio shell), so the mixer lists Brave; the video's
listening opens a session under python. Windows lets any client name an
audio session and give it an icon (IAudioSessionControl::SetDisplayName /
SetIconPath), so both rows can read "TwistedPair" with the app's icon. A
session exists only while its process has sound open, so the labelling is
tried again until it takes. Plain ctypes COM, no extra packages; nothing on
other platforms.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import sys
import threading

log = logging.getLogger(__name__)
PVOID = ctypes.c_void_p
HRESULT = ctypes.c_long
S_OK = 0
CLSCTX_ALL = 23
COINIT_MULTITHREADED = 0
_com = threading.local()     # COM is set up once per thread (the daemon labels every few seconds)
E_RENDER, DEVICE_STATE_ACTIVE = 0, 1
CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
IID_IAudioSessionManager2 = "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}"
IID_IAudioSessionControl2 = "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}"

if sys.platform == "win32":
    ole32 = ctypes.windll.ole32
else:                                   # pragma: no cover
    ole32 = None


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text: str):
        g = cls()
        ole32.IIDFromString(text, ctypes.byref(g))
        return g


def vtbl(obj, index: int, restype, *argtypes):
    """Call method `index` of the COM object `obj` (a pointer to a pointer to a vtable)."""
    table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(PVOID))[0], ctypes.POINTER(PVOID))
    proto = ctypes.WINFUNCTYPE(restype, PVOID, *argtypes)
    return proto(table[index])


def release(obj) -> None:
    if obj:
        vtbl(obj, 2, ctypes.c_ulong)(obj)


def query(obj, iid: str):
    out = PVOID()
    g = GUID.of(iid)
    hr = vtbl(obj, 0, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(PVOID))(obj, ctypes.byref(g), ctypes.byref(out))
    return out if hr == S_OK and out else None


def co_string(p) -> str:
    """A string the audio engine allocated (CoTaskMemAlloc), freed."""
    if not p:
        return ""
    text = ctypes.wstring_at(p)
    ole32.CoTaskMemFree(p)
    return text


def render_devices() -> list:
    """Every active playback device (the mixer shows the default one's sessions, but a
    session may sit on another)."""
    enum = PVOID()
    clsid, iid = GUID.of(CLSID_MMDeviceEnumerator), GUID.of(IID_IMMDeviceEnumerator)
    hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(enum))
    if hr != S_OK or not enum:
        raise OSError(f"CoCreateInstance(MMDeviceEnumerator): 0x{hr & 0xFFFFFFFF:08X}")
    devices = []
    try:
        coll = PVOID()
        hr = vtbl(enum, 3, HRESULT, ctypes.c_int, wt.DWORD, ctypes.POINTER(PVOID))(      # EnumAudioEndpoints
            enum, E_RENDER, DEVICE_STATE_ACTIVE, ctypes.byref(coll))
        if hr != S_OK or not coll:
            return devices
        try:
            n = wt.UINT()
            vtbl(coll, 3, HRESULT, ctypes.POINTER(wt.UINT))(coll, ctypes.byref(n))        # GetCount
            for i in range(n.value):
                dev = PVOID()
                if vtbl(coll, 4, HRESULT, wt.UINT, ctypes.POINTER(PVOID))(coll, i, ctypes.byref(dev)) == S_OK and dev:
                    devices.append(dev)                                                     # Item
        finally:
            release(coll)
    finally:
        release(enum)
    return devices


def sessions(device) -> list:
    """[(session control 2, pid)] on a device; the caller releases the controls."""
    mgr = PVOID()
    iid = GUID.of(IID_IAudioSessionManager2)
    hr = vtbl(device, 3, HRESULT, ctypes.POINTER(GUID), wt.DWORD, PVOID, ctypes.POINTER(PVOID))(   # Activate
        device, ctypes.byref(iid), CLSCTX_ALL, None, ctypes.byref(mgr))
    if hr != S_OK or not mgr:
        return []
    out = []
    try:
        en = PVOID()
        if vtbl(mgr, 5, HRESULT, ctypes.POINTER(PVOID))(mgr, ctypes.byref(en)) != S_OK or not en:   # GetSessionEnumerator
            return out
        try:
            n = ctypes.c_int()
            vtbl(en, 3, HRESULT, ctypes.POINTER(ctypes.c_int))(en, ctypes.byref(n))                 # GetCount
            for i in range(n.value):
                ctl = PVOID()
                if vtbl(en, 4, HRESULT, ctypes.c_int, ctypes.POINTER(PVOID))(en, i, ctypes.byref(ctl)) != S_OK or not ctl:
                    continue                                                                        # GetSession
                ctl2 = query(ctl, IID_IAudioSessionControl2)
                release(ctl)
                if not ctl2:
                    continue
                pid = wt.DWORD()
                vtbl(ctl2, 14, HRESULT, ctypes.POINTER(wt.DWORD))(ctl2, ctypes.byref(pid))        # GetProcessId
                out.append((ctl2, int(pid.value)))
        finally:
            release(en)
    finally:
        release(mgr)
    return out


def display_name(ctl) -> str:
    p = PVOID()
    vtbl(ctl, 4, HRESULT, ctypes.POINTER(PVOID))(ctl, ctypes.byref(p))                              # GetDisplayName
    return co_string(p)


def icon_path(ctl) -> str:
    p = PVOID()
    vtbl(ctl, 6, HRESULT, ctypes.POINTER(PVOID))(ctl, ctypes.byref(p))                              # GetIconPath
    return co_string(p)


def label_sessions(pids, name: str, icon=None) -> int:
    """Name (and give the icon to) every audio session of these processes.
    Returns how many sessions were labelled; 0 when none has sound open yet.
    The name and the icon are checked apart: the icon used to be set only
    with the name, so a session that kept its name never got it back."""
    if sys.platform != "win32" or not pids:
        return 0
    icon = str(icon) if icon else ""
    if not getattr(_com, "ready", False):
        # kept for the thread's life; Qt's thread (single-threaded COM) refuses and stays as it is
        ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        _com.ready = True
    done = 0
    try:
        for dev in render_devices():
            try:
                for ctl, pid in sessions(dev):
                    try:
                        if pid in pids:
                            if display_name(ctl) != name:
                                vtbl(ctl, 5, HRESULT, wt.LPCWSTR, PVOID)(ctl, name, None)          # SetDisplayName
                            if icon and icon_path(ctl) != icon:
                                vtbl(ctl, 7, HRESULT, wt.LPCWSTR, PVOID)(ctl, icon, None)          # SetIconPath
                            done += 1
                    finally:
                        release(ctl)
            finally:
                release(dev)
    except OSError as e:
        log.debug("audio sessions: %s", e)
    return done


from .launch import ICON_FILE  # noqa: E402  (the app's one icon path)


def descendants(root_pid: int) -> set:
    """The process and every process under it (the browser's helpers hold its
    sound), from a snapshot of the process list."""
    out = {int(root_pid)}
    if sys.platform != "win32" or not root_pid:
        return out
    kernel32 = ctypes.windll.kernel32
    TH32CS_SNAPPROCESS = 0x2

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:      # INVALID_HANDLE_VALUE, as a pointer-sized value
        return out
    parents = {}
    try:
        e = PROCESSENTRY32()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            parents[int(e.th32ProcessID)] = int(e.th32ParentProcessID)
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(snap)
    grew = True
    while grew:
        grew = False
        for pid, parent in parents.items():
            if parent in out and pid not in out:
                out.add(pid)
                grew = True
    return out


def label_tree(root_pid: int, name: str, icon=None) -> int:
    """Name the sessions of a process and its helpers."""
    return label_sessions(descendants(root_pid), name, icon)
