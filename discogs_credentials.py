import ctypes
import os
from ctypes import wintypes


_TARGET = "Tagger/Discogs"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_CredentialPointer = ctypes.POINTER(_Credential)
_advapi = None
if os.name == "nt":
    _advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    _advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_CredentialPointer)]
    _advapi.CredReadW.restype = wintypes.BOOL
    _advapi.CredWriteW.argtypes = [_CredentialPointer, wintypes.DWORD]
    _advapi.CredWriteW.restype = wintypes.BOOL
    _advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _advapi.CredDeleteW.restype = wintypes.BOOL
    _advapi.CredFree.argtypes = [ctypes.c_void_p]
    _advapi.CredFree.restype = None


def load_discogs_token():
    if _advapi is None:
        return ""
    credential = _CredentialPointer()
    if not _advapi.CredReadW(_TARGET, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
        error = ctypes.get_last_error()
        if error == _ERROR_NOT_FOUND:
            return ""
        raise ctypes.WinError(error)
    try:
        data = credential.contents
        return ctypes.string_at(data.CredentialBlob, data.CredentialBlobSize).decode("utf-8")
    finally:
        _advapi.CredFree(credential)


def save_discogs_token(token):
    """Conserve le jeton dans Windows, ou le supprime si le champ a été vidé."""
    if _advapi is None:
        return False
    if not token:
        if not _advapi.CredDeleteW(_TARGET, _CRED_TYPE_GENERIC, 0):
            error = ctypes.get_last_error()
            if error != _ERROR_NOT_FOUND:
                raise ctypes.WinError(error)
        return True

    encoded = token.encode("utf-8")
    blob = ctypes.create_string_buffer(encoded)
    credential = _Credential(
        Type=_CRED_TYPE_GENERIC,
        TargetName=_TARGET,
        CredentialBlobSize=len(encoded),
        CredentialBlob=ctypes.cast(blob, ctypes.c_void_p),
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
        UserName="Discogs",
    )
    if not _advapi.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return True
