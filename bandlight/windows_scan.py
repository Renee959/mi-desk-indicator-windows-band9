"""Refresh the local Win32 Bluetooth Classic discovery record."""
import ctypes
from ctypes import wintypes as wt

class Search(ctypes.Structure):
    _fields_ = [('size', wt.DWORD), ('authenticated', wt.BOOL), ('remembered', wt.BOOL),
                ('unknown', wt.BOOL), ('connected', wt.BOOL), ('inquiry', wt.BOOL),
                ('timeout', wt.BYTE), ('radio', wt.HANDLE)]

class SystemTime(ctypes.Structure):
    _fields_ = [(name, wt.WORD) for name in
                ('year', 'month', 'weekday', 'day', 'hour', 'minute', 'second', 'millisecond')]

class DeviceInfo(ctypes.Structure):
    _fields_ = [('size', wt.DWORD), ('address', ctypes.c_ulonglong), ('device_class', wt.DWORD),
                ('connected', wt.BOOL), ('remembered', wt.BOOL), ('authenticated', wt.BOOL),
                ('seen', SystemTime), ('used', SystemTime), ('name', ctypes.c_wchar * 248)]

def refresh_device(address):
    target = int(address.replace(':', ''), 16)
    bluetooth = ctypes.WinDLL('bthprops.cpl', use_last_error=True)
    bluetooth.BluetoothFindFirstDevice.argtypes = [ctypes.POINTER(Search), ctypes.POINTER(DeviceInfo)]
    bluetooth.BluetoothFindFirstDevice.restype = wt.HANDLE
    bluetooth.BluetoothFindNextDevice.argtypes = [wt.HANDLE, ctypes.POINTER(DeviceInfo)]
    bluetooth.BluetoothFindDeviceClose.argtypes = [wt.HANDLE]
    search = Search(ctypes.sizeof(Search), 1, 1, 1, 1, 1, 6, None)
    info = DeviceInfo(size=ctypes.sizeof(DeviceInfo))
    handle = bluetooth.BluetoothFindFirstDevice(ctypes.byref(search), ctypes.byref(info))
    if handle is None:
        return False
    try:
        while info.address != target:
            if not bluetooth.BluetoothFindNextDevice(handle, ctypes.byref(info)):
                return False
        return True
    finally:
        bluetooth.BluetoothFindDeviceClose(handle)
