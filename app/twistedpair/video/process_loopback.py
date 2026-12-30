"""Capture the sound of one process tree (the audio shell: the browser that
plays Spotify) and nothing else: Windows 10 2004+ "process loopback"
(ActivateAudioInterfaceAsync on VAD\\Process_Loopback), through ctypes, no
extra package. The result quacks like the PyAudio stream audio_capture.py
reads (get_read_available, read), so the capture loop and the beat tracker
stay as they are. Returns None where the API is missing (older Windows) so
the caller falls back to the whole PC's output.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import struct
import sys
import threading
import time

log = logging.getLogger(__name__)

RATE, CHANNELS = 48000, 2                   # the format we ask for; the engine converts to it
BUFFER_100NS = 2_000_000                    # 200 ms of buffer on the engine's side

if sys.platform == "win32":
    ole32 = ctypes.WinDLL("ole32")
    mmdevapi = ctypes.WinDLL("mmdevapi")
else:                                       # never used off Windows: Linux has PipeWire per stream
    ole32 = mmdevapi = None


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text: str):
        g = cls()
        ole32.IIDFromString(text, ctypes.byref(g))
        return g

    def same(self, other) -> bool:
        return bytes(self) == bytes(other)


IID_IUnknown = "{00000000-0000-0000-C000-000000000046}"
IID_IAgileObject = "{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}"
IID_IActivateAudioInterfaceCompletionHandler = "{41D949AB-9862-444A-80F6-C261334DA5EB}"
IID_IAudioClient = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
IID_IAudioCaptureClient = "{C8ADBD64-E71E-48A0-A4DE-185C395CD317}"
VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"
AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
VT_BLOB = 0x41
COINIT_MULTITHREADED = 0x0
S_OK = 0
E_NOINTERFACE = 0x80004002


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", wt.WORD), ("r1", wt.WORD), ("r2", wt.WORD), ("r3", wt.WORD),
                ("cbSize", wt.ULONG), ("pBlobData", ctypes.c_void_p)]


HRESULT = ctypes.c_long
PVOID = ctypes.c_void_p


def vtbl(obj, index: int, restype, *argtypes):
    """Call method `index` of the COM object `obj` (a pointer to a pointer to a vtable)."""
    table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(PVOID))[0], ctypes.POINTER(PVOID))
    proto = ctypes.WINFUNCTYPE(restype, PVOID, *argtypes)
    return proto(table[index])


def release(obj) -> None:
    if obj:
        vtbl(obj, 2, ctypes.c_ulong)(obj)


# ---------- the completion handler: a COM object written by hand ----------

QI_PROTO = ctypes.WINFUNCTYPE(HRESULT, PVOID, ctypes.POINTER(GUID), ctypes.POINTER(PVOID))
REF_PROTO = ctypes.WINFUNCTYPE(ctypes.c_ulong, PVOID)
DONE_PROTO = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID)


class HandlerVtbl(ctypes.Structure):
    _fields_ = [("QueryInterface", QI_PROTO), ("AddRef", REF_PROTO), ("Release", REF_PROTO),
                ("ActivateCompleted", DONE_PROTO)]


class HandlerObj(ctypes.Structure):
    _fields_ = [("lpVtbl", ctypes.POINTER(HandlerVtbl))]


class CompletionHandler:
    """IActivateAudioInterfaceCompletionHandler (and IAgileObject, so the
    system may call it from any thread). Lives as long as `self` does."""

    def __init__(self):
        self.done = threading.Event()
        self.operation = None
        known = [GUID.of(IID_IUnknown), GUID.of(IID_IAgileObject),
                 GUID.of(IID_IActivateAudioInterfaceCompletionHandler)]

        def query(this, riid, out):
            if any(riid.contents.same(k) for k in known):
                out[0] = this
                return S_OK
            out[0] = None
            return E_NOINTERFACE

        def completed(this, op):
            self.operation = op
            self.done.set()
            return S_OK

        self._fns = (QI_PROTO(query), REF_PROTO(lambda this: 2), REF_PROTO(lambda this: 1), DONE_PROTO(completed))
        self.vtbl = HandlerVtbl(*self._fns)
        self.obj = HandlerObj(ctypes.pointer(self.vtbl))

    def pointer(self):
        return ctypes.cast(ctypes.pointer(self.obj), PVOID)


# ---------- the stream ----------

class ProcessLoopbackStream:
    """Float32 interleaved frames from one process tree's sound. The shape
    PyAudio's stream has, for audio_capture's loop."""

    def __init__(self, pid: int):
        self.pid = pid
        self.client = None
        self.capture = None
        self.rate, self.channels = RATE, CHANNELS
        self.frame_bytes = 4 * CHANNELS
        self.pending = bytearray()
        self.closed = False
        self._open()

    def _open(self) -> None:
        ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        params = struct.pack("<III", AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, self.pid,
                             PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE)
        buf = ctypes.create_string_buffer(params, len(params))
        pv = PROPVARIANT()
        pv.vt = VT_BLOB
        pv.cbSize = len(params)
        pv.pBlobData = ctypes.cast(buf, ctypes.c_void_p)
        handler = CompletionHandler()
        op = PVOID()
        iid = GUID.of(IID_IAudioClient)
        mmdevapi.ActivateAudioInterfaceAsync.restype = HRESULT
        mmdevapi.ActivateAudioInterfaceAsync.argtypes = [wt.LPCWSTR, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT),
                                                         PVOID, ctypes.POINTER(PVOID)]
        hr = mmdevapi.ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, ctypes.byref(iid),
                                                  ctypes.byref(pv), handler.pointer(), ctypes.byref(op))
        if hr != S_OK:
            raise OSError(f"ActivateAudioInterfaceAsync failed: 0x{hr & 0xFFFFFFFF:08X}")
        if not handler.done.wait(5.0):
            release(op)
            raise OSError("process loopback activation timed out")
        # IActivateAudioInterfaceAsyncOperation::GetActivateResult(HRESULT*, IUnknown**) is slot 3
        result = HRESULT()
        unk = PVOID()
        hr = vtbl(op, 3, HRESULT, ctypes.POINTER(HRESULT), ctypes.POINTER(PVOID))(op, ctypes.byref(result),
                                                                                      ctypes.byref(unk))
        release(op)
        if hr != S_OK or result.value != S_OK or not unk:
            raise OSError(f"process loopback activation result: 0x{result.value & 0xFFFFFFFF:08X}")
        self.client = unk
        fmt = WAVEFORMATEX(3, CHANNELS, RATE, RATE * 4 * CHANNELS, 4 * CHANNELS, 32, 0)   # 3 = IEEE float
        # IAudioClient::Initialize is slot 3: (ShareMode, StreamFlags, hnsBufferDuration, hnsPeriodicity, *pFormat, *AudioSessionGuid)
        hr = vtbl(self.client, 3, HRESULT, ctypes.c_int, wt.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                  ctypes.POINTER(WAVEFORMATEX), PVOID)(self.client, AUDCLNT_SHAREMODE_SHARED,
                                                       AUDCLNT_STREAMFLAGS_LOOPBACK, BUFFER_100NS, 0,
                                                       ctypes.byref(fmt), None)
        if hr != S_OK:
            raise OSError(f"IAudioClient::Initialize failed: 0x{hr & 0xFFFFFFFF:08X}")
        cap = PVOID()
        cid = GUID.of(IID_IAudioCaptureClient)
        hr = vtbl(self.client, 14, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(PVOID))(   # GetService
            self.client, ctypes.byref(cid), ctypes.byref(cap))
        if hr != S_OK or not cap:
            raise OSError(f"IAudioClient::GetService failed: 0x{hr & 0xFFFFFFFF:08X}")
        self.capture = cap
        hr = vtbl(self.client, 10, HRESULT)(self.client)                                     # Start
        if hr != S_OK:
            raise OSError(f"IAudioClient::Start failed: 0x{hr & 0xFFFFFFFF:08X}")

    def _pull(self) -> None:
        """Every packet the engine has into `pending`."""
        while True:
            n = wt.UINT()
            hr = vtbl(self.capture, 5, HRESULT, ctypes.POINTER(wt.UINT))(self.capture, ctypes.byref(n))  # GetNextPacketSize
            if hr != S_OK or n.value == 0:
                return
            data = PVOID()
            frames = wt.UINT()
            flags = wt.DWORD()
            hr = vtbl(self.capture, 3, HRESULT, ctypes.POINTER(PVOID), ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.DWORD),
                      PVOID, PVOID)(self.capture, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags), None, None)
            if hr != S_OK:
                return
            count = frames.value * self.frame_bytes
            if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data:
                self.pending += bytes(count)
            else:
                self.pending += ctypes.string_at(data, count)
            vtbl(self.capture, 4, HRESULT, wt.UINT)(self.capture, frames)                     # ReleaseBuffer

    def get_read_available(self) -> int:
        self._pull()
        return len(self.pending) // self.frame_bytes

    def read(self, frames: int, exception_on_overflow: bool = False) -> bytes:
        while len(self.pending) < frames * self.frame_bytes and not self.closed:
            self._pull()
            if len(self.pending) < frames * self.frame_bytes:
                time.sleep(0.003)
        n = frames * self.frame_bytes
        out = bytes(self.pending[:n])
        del self.pending[:n]
        return out

    def stop_stream(self) -> None:
        if self.client:
            vtbl(self.client, 11, HRESULT)(self.client)                                       # Stop

    def close(self) -> None:
        self.closed = True
        release(self.capture)
        release(self.client)
        self.capture = self.client = None


class FakePortAudio:
    """What audio_capture closes after the stream: nothing to do here."""

    def terminate(self) -> None:
        pass


def open_process_loopback(pid: int):
    """(pa, stream, rate, channels, name) for audio_capture, or None when the
    API is not there (Windows before 10 2004) or the activation fails."""
    if mmdevapi is None or not hasattr(mmdevapi, "ActivateAudioInterfaceAsync"):
        return None
    try:
        stream = ProcessLoopbackStream(int(pid))
    except OSError as e:
        log.warning("process loopback for pid %s: %s", pid, e)
        return None
    return FakePortAudio(), stream, stream.rate, stream.channels, f"process {pid}"
