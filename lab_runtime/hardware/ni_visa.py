"""Small Windows NI-VISA binding for a local receive-only diagnostic.

The 64-bit ABI follows NI's visa.h. Resource lookup never opens an instrument.
No command writer, line control, remote resource or arbitrary DLL path is exposed.
"""

import ctypes as c
import re
import sys
import time
from contextlib import contextmanager

PORT = "COM10"
MAX_BYTES = 64
VI_ERROR_RSRC_NFOUND = -1073807343
VI_ERROR_TMO = -1073807339
VI_EXCLUSIVE_LOCK = 1
VI_INTF_ASRL = 4
VI_ATTR_RSRC_IMPL_VERSION = 0x3FFF0003
VI_ATTR_INTF_INST_NAME = 0xBFFF00E9
VI_ATTR_ASRL_FLOW_CNTRL = 0x3FFF0025
VI_ATTR_ASRL_AVAIL_NUM = 0x3FFF00AC
VI_ATTR_ASRL_BAUD = 0x3FFF0021
VI_ATTR_TMO_VALUE = 0x3FFF001A

U32, U16, PTR = c.c_uint32, c.c_uint16, c.c_void_p
SIGNATURES = {
    "viOpenDefaultRM": (PTR,),
    "viClose": (U32,),
    "viFindRsrc": (U32, c.c_char_p, PTR, PTR, PTR),
    "viFindNext": (U32, PTR),
    "viParseRsrcEx": (U32, c.c_char_p, PTR, PTR, PTR, PTR, PTR),
    "viGetAttribute": (U32, U32, PTR),
    "viOpen": (U32, c.c_char_p, U32, U32, PTR),
    "viSetAttribute": (U32, U32, c.c_size_t),
    "viRead": (U32, PTR, U32, PTR),
}


class VisaError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def valid_port(port):
    return (isinstance(port, str) and re.fullmatch(r"COM[1-9][0-9]{0,3}", port) is not None
            and int(port[3:]) <= 4096)


def _check(code):
    if code >= 0:
        return
    if code in (-1073807345, -1073807246):
        raise VisaError("resource_busy", "Serial port busy or locked. Do not interrupt another instrument session.")
    if code == VI_ERROR_RSRC_NFOUND:
        raise VisaError("resource_not_found", "No matching local serial resource. Check the port binding in NI MAX.")
    if code == VI_ERROR_TMO:
        raise VisaError("visa_timeout", "The NI-VISA operation timed out. No retry was attempted.")
    raise VisaError("visa_error", f"NI-VISA returned 0x{code & 0xffffffff:08X}. Check the local NI-VISA installation.")


def _library():
    if sys.platform != "win32" or c.sizeof(PTR) != 8:
        raise VisaError("unsupported_platform", "The LCU diagnostic requires a Windows host with 64-bit NI-VISA.")
    try:
        # LOAD_LIBRARY_SEARCH_SYSTEM32. Do not search the project directory or PATH.
        dll = c.WinDLL("nivisa64.dll", winmode=0x800)
        for name, args in SIGNATURES.items():
            func = getattr(dll, name)
            func.argtypes, func.restype = args, c.c_int32
        return dll
    except (AttributeError, OSError) as error:
        raise VisaError("runtime_unavailable", "The 64-bit NI-VISA runtime is missing or incompatible.") from error


@contextmanager
def manager():
    dll = _library()
    handle = U32()
    _check(dll.viOpenDefaultRM(c.byref(handle)))
    try:
        yield LocalVisa(dll, handle)
    finally:
        _check(dll.viClose(handle))


class LocalVisa:
    def __init__(self, dll, rm):
        self.dll, self.rm = dll, rm

    def _number(self, handle, attribute, kind=U32):
        value = kind()
        _check(self.dll.viGetAttribute(handle, attribute, c.byref(value)))
        return value.value

    def version(self):
        value = self._number(self.rm, VI_ATTR_RSRC_IMPL_VERSION)
        return f"{value >> 20}.{(value >> 8) & 0xfff}.{value & 0xff}"

    def _parse(self, name):
        kind, number = U16(), U16()
        group, canonical, alias = (c.create_string_buffer(512) for _ in range(3))
        _check(self.dll.viParseRsrcEx(self.rm, name, c.byref(kind), c.byref(number), group, canonical, alias))
        if (kind.value != VI_INTF_ASRL or group.value != b"INSTR"
                or canonical.value != f"ASRL{number.value}::INSTR".encode()):
            raise VisaError("mapping_mismatch", "Expected a local NI-VISA serial instrument.")
        return canonical.value, alias.value.upper()

    def resolve(self, port):
        if not valid_port(port):
            raise VisaError("mapping_mismatch", "Expected a local Windows COM number.")
        expected = port.encode("ascii")
        # The slash restricts NI discovery to the local host. ASRL10 may be LPT1.
        found, count, name = U32(), U32(), c.create_string_buffer(512)
        _check(self.dll.viFindRsrc(self.rm, b"/ASRL?*::INSTR", c.byref(found), c.byref(count), name))
        try:
            if not 1 <= count.value <= 256:
                raise VisaError("inventory_invalid", "Unexpected NI-VISA serial resource count.")
            matches = []
            for index in range(count.value):
                if index:
                    _check(self.dll.viFindNext(found, name))
                if not re.fullmatch(rb"ASRL[0-9]+::INSTR", name.value):
                    continue
                canonical, alias = self._parse(name.value)
                if canonical == name.value and alias == expected:
                    matches.append(canonical)
        finally:
            _check(self.dll.viClose(found))
        if not matches:
            _check(VI_ERROR_RSRC_NFOUND)
        if len(matches) != 1 or self._parse(expected) != (matches[0], expected):
            raise VisaError("mapping_mismatch", f"{port} must have one unambiguous local NI-VISA mapping.")
        return matches[0].decode("ascii")

    def receive(self, resource, result):
        """An isolated, approved test only. Opening serial can change DTR even without a write."""
        port = result["port"]
        if self.resolve(port) != resource:
            raise VisaError("mapping_changed", "NI-VISA mapping changed. Request a new check.")
        session = U32()
        _check(self.dll.viOpen(self.rm, resource.encode("ascii"), VI_EXCLUSIVE_LOCK, 250, c.byref(session)))
        result.update(serial_port_opened=True, session_closed=False)
        try:
            interface = c.create_string_buffer(512)
            _check(self.dll.viGetAttribute(session, VI_ATTR_INTF_INST_NAME, interface))
            # NI returns e.g. "ASRL11 (COM10 - USB Serial Port)" or "COM10".
            asrl = resource.split("::")[0].encode()
            pattern = rb"^(?:" + re.escape(asrl) + rb" \()?" + port.encode("ascii") + rb"(?:\Z|[ )-])"
            if not re.match(pattern, interface.value.upper()):
                raise VisaError("mapping_mismatch", f"The open VISA interface did not identify {port}. No bytes read.")
            if self._number(session, VI_ATTR_ASRL_FLOW_CNTRL, U16) != 0:
                raise VisaError("flow_control", "Unexpected serial flow control. No bytes read.")
            result["session_baud"] = self._number(session, VI_ATTR_ASRL_BAUD)
            # Set only the I/O timeout. No guessed line settings, probe or handshake.
            _check(self.dll.viSetAttribute(session, VI_ATTR_TMO_VALUE, 150))
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                available = self._number(session, VI_ATTR_ASRL_AVAIL_NUM)
                if available:
                    size = min(available, MAX_BYTES)
                    data, count = c.create_string_buffer(size), U32()
                    _check(self.dll.viRead(session, data, size, c.byref(count)))
                    if count.value > size:
                        raise VisaError("invalid_read", "Unexpected NI-VISA read length.")
                    return data.raw[:count.value]
                time.sleep(0.05)
            return b""
        finally:
            if self.dll.viClose(session) < 0:
                raise VisaError("close_unconfirmed", "NI-VISA could not confirm session closure. Check locally before retrying.")
            result["session_closed"] = True
