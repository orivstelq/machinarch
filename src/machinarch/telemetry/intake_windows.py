"""Windows equivalents for the intake directory and file checks."""

import stat
import sys
from pathlib import Path

if sys.platform == "win32":
    import ctypes as ct
    import msvcrt
    import os

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _security = ct.WinDLL("advapi32", use_last_error=True)
    _kernel.GetCurrentProcess.restype = ct.c_void_p
    _kernel.CreateFileW.restype = ct.c_void_p
    _invalid_handle = ct.c_void_p(-1).value
    _private_aces = "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"

    def private_directory(path: Path) -> bool:
        """Require CPython's private mkdir ACL and ownership by the process user."""
        entry = path.lstat()
        if not stat.S_ISDIR(entry.st_mode) or entry.st_file_attributes & 0x400:
            return False
        owner, descriptor = ct.c_void_p(), ct.c_void_p()
        owner_and_dacl = 1 | 4
        result = _security.GetNamedSecurityInfoW(
            ct.c_wchar_p(os.fspath(path)),
            1,
            owner_and_dacl,
            ct.byref(owner),
            None,
            None,
            None,
            ct.byref(descriptor),
        )
        if result:
            return False
        acl = ct.c_wchar_p()
        token = ct.c_void_p()
        try:
            if not _security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, 1, 4, ct.byref(acl), None
            ):
                return False
            if acl.value not in ("D:P" + _private_aces, "D:PAI" + _private_aces):
                return False
            if not _security.OpenProcessToken(
                ct.c_void_p(_kernel.GetCurrentProcess()), 8, ct.byref(token)
            ):
                return False
            # The token's default owner can be Administrators for an elevated process.
            for information in (1, 4):  # TokenUser, TokenOwner
                size = ct.c_ulong()
                _security.GetTokenInformation(token, information, None, 0, ct.byref(size))
                if not size.value:
                    return False
                data = ct.create_string_buffer(size.value)
                if not _security.GetTokenInformation(
                    token, information, data, size, ct.byref(size)
                ):
                    return False
                # Both structures start with PSID.
                sid = ct.cast(data, ct.POINTER(ct.c_void_p))[0]
                if _security.EqualSid(owner, ct.c_void_p(sid)):
                    return True
            return False
        finally:
            if token.value is not None:
                _kernel.CloseHandle(token)
            if acl.value is not None:
                _kernel.LocalFree(acl)
            _kernel.LocalFree(descriptor)

    def open_header(name: str, flags: int) -> int:
        """Open an existing disk file without following its final reparse point."""
        handle = ct.c_void_p(
            _kernel.CreateFileW(ct.c_wchar_p(name), 0x80000000, 7, None, 3, 0x200000, None)
        )
        if handle.value is None or handle.value == _invalid_handle:
            raise ct.WinError(ct.get_last_error())
        try:
            attributes = (ct.c_ulong * 2)()
            if (
                _kernel.GetFileType(handle) != 1
                or not _kernel.GetFileInformationByHandleEx(
                    handle, 9, attributes, ct.sizeof(attributes)
                )
                or attributes[0] & 0x400
            ):
                raise OSError("unsafe intake file")
            fd = msvcrt.open_osfhandle(handle.value, flags | os.O_BINARY)
            handle = ct.c_void_p()
        finally:
            if handle.value is not None:
                _kernel.CloseHandle(handle)
        return fd
