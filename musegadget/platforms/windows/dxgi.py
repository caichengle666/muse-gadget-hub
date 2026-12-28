"""Fast repeated screen reads through DXGI Desktop Duplication.

GDI BitBlt from the screen costs ~25 ms on some machines (it waits on the
compositor). Desktop Duplication hands over each composed frame instead:
when nothing changed it answers in microseconds and the last read still
holds, and a changed small area costs a copy of a few pixels.

It is not available everywhere (some remote sessions, rotated screens,
no D3D11), so ``Duplicator`` raises ``DxgiError`` and callers fall back to
GDI. One Duplicator watches one fixed area on one monitor; it belongs to
the thread that made it. The image has no mouse cursor, like BitBlt.
"""

from __future__ import annotations

import os

WAIT_TIMEOUT = 0x887A0027 - (1 << 32)     # DXGI_ERROR_WAIT_TIMEOUT
ACCESS_LOST = 0x887A0026 - (1 << 32)      # DXGI_ERROR_ACCESS_LOST (mode change, UAC, lock)
NOT_FOUND = 0x887A0002 - (1 << 32)        # DXGI_ERROR_NOT_FOUND (end of enumeration)
FIRST_FRAME_MS = 200        # wait for the first frame when there is no image yet
BGRA = 87                   # DXGI_FORMAT_B8G8R8A8_UNORM
USAGE_STAGING, CPU_ACCESS_READ, MAP_READ = 3, 0x20000, 1
ROTATION_IDENTITY = (0, 1)  # UNSPECIFIED, IDENTITY

# vtable slots
QI, RELEASE = 0, 2
FACTORY1_ENUM_ADAPTERS1 = 12
ADAPTER_ENUM_OUTPUTS = 7
OUTPUT_GET_DESC = 7
OUTPUT1_DUPLICATE = 22
DUPL_ACQUIRE, DUPL_RELEASE_FRAME = 8, 14
DEVICE_CREATE_TEXTURE2D = 5
CONTEXT_MAP, CONTEXT_UNMAP, CONTEXT_COPY_REGION = 14, 15, 46

IID_FACTORY1 = "{770aae78-f26f-4dba-a829-253c83d1b387}"
IID_OUTPUT1 = "{00cddea8-939b-4b83-a340-a685226666cc}"
IID_TEXTURE2D = "{6f15aaf2-d208-4e89-9ab4-489535d34f9c}"


class DxgiError(Exception):
    """Desktop Duplication is not usable here; read the screen with GDI."""


class NoImageYet(Exception):
    """Duplication works but has not delivered a desktop image yet (a static
    screen sends none until something is drawn); read this once with GDI
    and hand the result to ``seed``."""


def local_box(area: tuple[int, int, int, int], output: tuple[int, int, int, int]):
    """Area (left, top, width, height) in desktop pixels -> (left, top, right,
    bottom) inside an output whose desktop rect is (left, top, right, bottom),
    or None when the area is not wholly on that output."""
    left, top, width, height = area
    o_left, o_top, o_right, o_bottom = output
    if width <= 0 or height <= 0:
        return None
    if left < o_left or top < o_top or left + width > o_right or top + height > o_bottom:
        return None
    return left - o_left, top - o_top, left - o_left + width, top - o_top + height


def pack_rows(data, pitch: int, width: int, height: int) -> bytes:
    """Rows of ``width`` BGRA pixels out of a mapped texture with row ``pitch``."""
    row = width * 4
    if pitch == row:
        return bytes(data[:row * height])
    return b"".join(bytes(data[y * pitch:y * pitch + row]) for y in range(height))


class Duplicator:
    def __init__(self, left: int, top: int, width: int, height: int) -> None:
        if os.name != "nt":
            raise DxgiError("Desktop Duplication needs Windows")
        self.area = (left, top, width, height)
        self.width, self.height = width, height
        self.last: bytes | None = None
        self._objects: list[int] = []
        self.duplication = None
        self._load()
        self.iid_texture = self._guid(IID_TEXTURE2D)
        try:
            self._open()
        except Exception:
            self.close()
            raise

    # -- COM plumbing ------------------------------------------------------

    def _load(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        try:
            self.dxgi = ctypes.WinDLL("dxgi")
            self.d3d11 = ctypes.WinDLL("d3d11")
        except OSError as exc:
            raise DxgiError(f"no DXGI/D3D11: {exc}") from None

    def _guid(self, text: str):
        class GUID(self.ct.Structure):
            _fields_ = [("a", self.ct.c_uint32), ("b", self.ct.c_uint16),
                        ("c", self.ct.c_uint16), ("d", self.ct.c_ubyte * 8)]
        guid = GUID()
        self.ct.oledll.ole32.CLSIDFromString(text, self.ct.byref(guid))
        return guid

    def _method(self, obj: int, index: int, *argtypes, restype=None):
        ct = self.ct
        vtable = ct.cast(ct.c_void_p(obj), ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
        proto = ct.WINFUNCTYPE(restype if restype is not None else ct.c_long,
                               ct.c_void_p, *argtypes)
        fn = proto(vtable[index])
        return lambda *args: fn(obj, *args)

    def _check(self, hr: int, what: str) -> None:
        if hr < 0:
            raise DxgiError(f"{what} failed (0x{hr & 0xFFFFFFFF:08X})")

    def _keep(self, pointer) -> int:
        value = pointer.value
        if not value:
            raise DxgiError("DXGI returned a null object")
        self._objects.append(value)
        return value

    def _release(self, obj: int | None) -> None:
        if obj:
            try:
                self._method(obj, RELEASE, restype=self.ct.c_ulong)()
            except Exception:
                pass
            if obj in self._objects:
                self._objects.remove(obj)

    # -- setup ---------------------------------------------------------------

    def _open(self) -> None:
        ct = self.ct
        factory = ct.c_void_p()
        self._check(self.dxgi.CreateDXGIFactory1(ct.byref(self._guid(IID_FACTORY1)),
                                                 ct.byref(factory)), "CreateDXGIFactory1")
        factory = self._keep(factory)
        adapter_index = 0
        while True:
            adapter = ct.c_void_p()
            hr = self._method(factory, FACTORY1_ENUM_ADAPTERS1, ct.c_uint, ct.c_void_p)(
                adapter_index, ct.byref(adapter))
            if hr == NOT_FOUND:
                raise DxgiError("the area is not on one monitor DXGI can duplicate")
            self._check(hr, "EnumAdapters1")
            adapter = self._keep(adapter)
            output_index = 0
            while True:
                output = ct.c_void_p()
                hr = self._method(adapter, ADAPTER_ENUM_OUTPUTS, ct.c_uint, ct.c_void_p)(
                    output_index, ct.byref(output))
                if hr == NOT_FOUND:
                    break
                self._check(hr, "EnumOutputs")
                output = self._keep(output)
                box = self._match(output)
                if box is not None:
                    self.box = box
                    self._duplicate(adapter, output)
                    for obj in (factory, adapter, output):
                        self._release(obj)
                    return
                self._release(output)
                output_index += 1
            self._release(adapter)
            adapter_index += 1

    def _match(self, output: int):
        ct, wt = self.ct, self.wt

        class Desc(ct.Structure):
            _fields_ = [("name", ct.c_wchar * 32), ("rect", wt.RECT), ("attached", wt.BOOL),
                        ("rotation", ct.c_uint), ("monitor", ct.c_void_p)]
        desc = Desc()
        self._check(self._method(output, OUTPUT_GET_DESC, ct.c_void_p)(ct.byref(desc)),
                    "IDXGIOutput::GetDesc")
        r = desc.rect
        box = local_box(self.area, (r.left, r.top, r.right, r.bottom))
        if box is not None and desc.rotation not in ROTATION_IDENTITY:
            raise DxgiError("rotated screen")
        return box if desc.attached else None

    def _duplicate(self, adapter: int, output: int) -> None:
        ct = self.ct
        device, context = ct.c_void_p(), ct.c_void_p()
        level = ct.c_uint()
        self._check(self.d3d11.D3D11CreateDevice(
            ct.c_void_p(adapter), 0, None, 0, None, 0, 7,       # UNKNOWN driver, SDK 7
            ct.byref(device), ct.byref(level), ct.byref(context)), "D3D11CreateDevice")
        self.device, self.context = self._keep(device), self._keep(context)
        output1 = ct.c_void_p()
        self._check(self._method(output, QI, ct.c_void_p, ct.c_void_p)(
            ct.byref(self._guid(IID_OUTPUT1)), ct.byref(output1)), "IDXGIOutput1")
        output1 = self._keep(output1)
        self.output1 = output1
        self._start_duplication()
        void = ct.c_int     # the return value of void methods is ignored
        self._copy_region = self._method(
            self.context, CONTEXT_COPY_REGION, ct.c_void_p, ct.c_uint, ct.c_uint, ct.c_uint,
            ct.c_uint, ct.c_void_p, ct.c_uint, ct.c_void_p, restype=void)
        self._map = self._method(self.context, CONTEXT_MAP, ct.c_void_p, ct.c_uint, ct.c_uint,
                                 ct.c_uint, ct.c_void_p)
        self._unmap = self._method(self.context, CONTEXT_UNMAP, ct.c_void_p, ct.c_uint,
                                   restype=void)

        class SampleDesc(ct.Structure):
            _fields_ = [("Count", ct.c_uint), ("Quality", ct.c_uint)]

        class TexDesc(ct.Structure):
            _fields_ = [("Width", ct.c_uint), ("Height", ct.c_uint), ("MipLevels", ct.c_uint),
                        ("ArraySize", ct.c_uint), ("Format", ct.c_uint), ("SampleDesc", SampleDesc),
                        ("Usage", ct.c_uint), ("BindFlags", ct.c_uint),
                        ("CPUAccessFlags", ct.c_uint), ("MiscFlags", ct.c_uint)]
        desc = TexDesc(self.width, self.height, 1, 1, BGRA, SampleDesc(1, 0),
                       USAGE_STAGING, 0, CPU_ACCESS_READ, 0)
        staging = ct.c_void_p()
        self._check(self._method(self.device, DEVICE_CREATE_TEXTURE2D, ct.c_void_p,
                                 ct.c_void_p, ct.c_void_p)(
            ct.byref(desc), None, ct.byref(staging)), "CreateTexture2D")
        self.staging = self._keep(staging)

    def _start_duplication(self) -> None:
        ct = self.ct
        duplication = ct.c_void_p()
        self._check(self._method(self.output1, OUTPUT1_DUPLICATE, ct.c_void_p, ct.c_void_p)(
            ct.c_void_p(self.device), ct.byref(duplication)),
            "DuplicateOutput (remote or protected session?)")
        self.duplication = self._keep(duplication)
        self._acquire = self._method(self.duplication, DUPL_ACQUIRE, ct.c_uint, ct.c_void_p,
                                     ct.c_void_p)
        self._release_frame = self._method(self.duplication, DUPL_RELEASE_FRAME)

    # -- reading -------------------------------------------------------------

    def grab(self) -> bytes:
        """Top-down BGRA bytes of the area; the last image when nothing changed."""
        try:
            return self._grab()
        except _Lost:
            # Mode change, lock screen, UAC desktop: duplicate again once.
            self._release(self.duplication)
            self.duplication = None
            self._start_duplication()
            self.last = None
            return self._grab()

    def _grab(self) -> bytes:
        ct = self.ct
        info = (ct.c_ubyte * 64)()          # DXGI_OUTDUPL_FRAME_INFO (48 bytes)
        resource = ct.c_void_p()
        timeout = 0 if self.last is not None else FIRST_FRAME_MS
        hr = self._acquire(timeout, ct.byref(info), ct.byref(resource))
        if hr == WAIT_TIMEOUT:
            if self.last is None:
                raise NoImageYet()
            return self.last
        if hr == ACCESS_LOST:
            raise _Lost("desktop duplication access lost (DXGI_ERROR_ACCESS_LOST)")
        self._check(hr, "AcquireNextFrame")
        try:
            # LastPresentTime 0: only the mouse moved and the desktop image
            # may be empty (black) - keep what we have instead of copying it.
            if int.from_bytes(bytes(info[:8]), "little", signed=True) != 0:
                self.last = self._copy(resource.value)
        finally:
            self._release_object(resource.value)
            self._release_frame()
        if self.last is None:
            raise NoImageYet()
        return self.last

    def seed(self, image: bytes) -> None:
        """Image to answer with until Duplication delivers its first frame."""
        if self.last is None and len(image) == self.width * self.height * 4:
            self.last = image

    def _release_object(self, obj: int | None) -> None:
        if obj:
            self._method(obj, RELEASE, restype=self.ct.c_ulong)()

    def _copy(self, resource: int) -> bytes:
        ct = self.ct
        texture = ct.c_void_p()
        self._check(self._method(resource, QI, ct.c_void_p, ct.c_void_p)(
            ct.byref(self.iid_texture), ct.byref(texture)), "ID3D11Texture2D")
        try:
            class Box(ct.Structure):
                _fields_ = [(n, ct.c_uint) for n in
                            ("left", "top", "front", "right", "bottom", "back")]
            left, top, right, bottom = self.box
            box = Box(left, top, 0, right, bottom, 1)
            self._copy_region(ct.c_void_p(self.staging), 0, 0, 0, 0, texture, 0, ct.byref(box))
        finally:
            self._release_object(texture.value)

        class Mapped(ct.Structure):
            _fields_ = [("data", ct.c_void_p), ("pitch", ct.c_uint), ("depth", ct.c_uint)]
        mapped = Mapped()
        self._check(self._map(ct.c_void_p(self.staging), 0, MAP_READ, 0, ct.byref(mapped)), "Map")
        try:
            size = mapped.pitch * (self.height - 1) + self.width * 4
            data = (ct.c_ubyte * size).from_address(mapped.data)
            return pack_rows(memoryview(data), mapped.pitch, self.width, self.height)
        finally:
            self._unmap(ct.c_void_p(self.staging), 0)

    def close(self) -> None:
        for obj in reversed(list(self._objects)):
            self._release(obj)
        self._objects.clear()
        self.duplication = None


class _Lost(DxgiError):
    """Access to the duplication was lost (mode change, lock screen, UAC desktop).
    A DxgiError, so a second loss right after duplicating again is handled by the
    callers' DxgiError fallback, not raised as an unknown exception."""
