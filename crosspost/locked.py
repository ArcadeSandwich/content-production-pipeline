"""Locks (encrypts) small secrets before they are saved on disk.

The key is a file of its own. On Windows it is also locked to the Windows account that made it, so
the files are useless on another PC or account. Elsewhere only the file's permissions guard the key.
"""
import os
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

WINDOWS = sys.platform == "win32"


class KeyProblem(Exception):
    """The key is there but can't be used, or a new one can't be made."""


def write(path, data):
    """Only for this user to read, and never half a file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_name(f"{path.name}.{secrets.token_hex(4)}.new")
    try:
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600),
                       "wb") as f:
            f.write(data)
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)


def _windows(data, lock):
    """Windows' own protection for the signed-in account (DPAPI)."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    crypt, kernel = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32")
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    call = crypt.CryptProtectData if lock else crypt.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     wintypes.DWORD, ctypes.POINTER(Blob)]
    call.restype = wintypes.BOOL
    held = ctypes.create_string_buffer(data, len(data))
    given, got = Blob(len(data), ctypes.cast(held, ctypes.c_void_p)), Blob()
    if not call(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(got)):   # 1 = never show a window
        raise KeyProblem(f"Windows error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(got.data, got.size)
    finally:
        kernel.LocalFree(got.data)


def _box(key_file):
    try:
        saved = key_file.read_bytes()
        return Fernet(_windows(saved, lock=False) if WINDOWS else saved)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as e:
        raise KeyProblem(type(e).__name__) from None


def prepare(key_file):
    """Make the key the first time. A key that can't be used is never replaced by itself."""
    key_file = Path(key_file)
    try:
        _box(key_file)
    except FileNotFoundError:
        key = Fernet.generate_key()
        try:
            write(key_file, _windows(key, lock=True) if WINDOWS else key)
        except OSError as e:
            raise KeyProblem(type(e).__name__) from None
        _box(key_file)


def lock(key_file, data):
    prepare(key_file)
    return _box(Path(key_file)).encrypt(data)


def unlock(key_file, data):
    try:
        return _box(Path(key_file)).decrypt(data)
    except FileNotFoundError:
        raise KeyProblem("the key is missing") from None
    except InvalidToken:
        raise KeyProblem("locked with another key, or damaged") from None
