"""Nonblocking process ownership of a lab lock file, released when the file closes."""

import os


def open_lock(path):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        # Sharing is denied until every duplicate handle closes, including the
        # one inherited by the instrument worker when it owns physical equipment.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel.CreateFileW
        create_file.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        )
        create_file.restype = wintypes.HANDLE
        handle = create_file(str(path), 0x80000000 | 0x40000000, 0, None, 4, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            error = ctypes.get_last_error()
            if error == 32:  # ERROR_SHARING_VIOLATION
                raise BlockingIOError(f"Another worker owns {path}")
            raise ctypes.WinError(error)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle(wintypes.HANDLE(handle))
            raise
        return os.fdopen(fd, "r+b")

    import fcntl

    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        handle.close()
        raise
    return handle
