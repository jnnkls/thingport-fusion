"""Saves the address and token in the macOS keychain or the Windows Credential Manager."""

import subprocess
import sys

SERVICE = "thingport-fusion"

if sys.platform == "darwin":

    def save(key, value):
        # Through stdin, so the value never shows in the process list. check_settings() limits its characters.
        command = f'add-generic-password -U -s {SERVICE} -a {key} -w "{value}"\n'
        subprocess.run(["/usr/bin/security", "-i"], input=command, text=True, check=True, capture_output=True)
        if load(key) != value:
            raise OSError("The keychain did not save the value.")

    def load(key):
        args = ["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", key, "-w"]
        done = subprocess.run(args, text=True, capture_output=True)
        return done.stdout.strip() if done.returncode == 0 else None

elif sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _GENERIC, _LOCAL_MACHINE = 1, 2  # CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE (this user, this computer)
    _api = ctypes.WinDLL("advapi32", use_last_error=True)
    _api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
    _api.CredWriteW.restype = wintypes.BOOL
    _api.CredReadW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential)),
    ]
    _api.CredReadW.restype = wintypes.BOOL
    _api.CredFree.argtypes = [ctypes.c_void_p]
    _api.CredFree.restype = None

    def save(key, value):
        blob = value.encode("utf-8")
        buffer = ctypes.create_string_buffer(blob, len(blob))
        credential = _Credential(
            Type=_GENERIC,
            TargetName=f"{SERVICE}/{key}",
            CredentialBlobSize=len(blob),
            CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)),
            Persist=_LOCAL_MACHINE,
            UserName=key,
        )
        if not _api.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())

    def load(key):
        found = ctypes.POINTER(_Credential)()
        if not _api.CredReadW(f"{SERVICE}/{key}", _GENERIC, 0, ctypes.byref(found)):
            return None
        try:
            return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode("utf-8")
        finally:
            _api.CredFree(found)
