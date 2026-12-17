#!/usr/bin/env python3
"""
Checks the Windows app (PyInstaller output) only uses DLLs and functions that Windows 7
SP1 has (with update KB2533623, which the installer checks for), as far as is known
here: no Windows 7 is available to test on in CI.

Every executable and DLL's imports are checked, except delay-loaded ones (only loaded
if used, which code supporting Windows 7 checks for first):
- Universal CRT DLLs (Windows 10 has them, but Windows 7 may not) must be bundled.
- Other API sets ('api-ms-win-*', 'ext-ms-*') and DLLs new in Windows 8+ must not be
  needed.
- Known functions new in Windows 8+ must not be imported from system DLLs.

Usage: check_win7_compat.py <dist/Olfactometer>
"""

import os
import sys

import pefile

WIN8_PLUS_DLLS = {
    'shcore.dll', 'dcomp.dll', 'd3d12.dll', 'mfreadwrite.dll', 'wintypes.dll',
    'combase.dll', 'coremessaging.dll', 'api-ms-win-core-path-l1-1-0.dll',
}

WIN8_PLUS_FUNCTIONS = {
    # kernel32
    'GetSystemTimePreciseAsFileTime', 'CreateFile2', 'CopyFile2', 'GetOverlappedResultEx',
    'GetCurrentThreadStackLimits', 'SetThreadInformation', 'GetThreadInformation',
    'GetProcessMitigationPolicy', 'SetProcessMitigationPolicy', 'PrefetchVirtualMemory',
    'GetFirmwareType', 'CreateFileMappingFromApp', 'MapViewOfFileFromApp',
    'VirtualAllocFromApp', 'GetPackageFamilyName', 'GetCurrentPackageId',
    'GetCurrentPackageFullName', 'GetPackagePath', 'WaitOnAddress',
    'WakeByAddressSingle', 'WakeByAddressAll', 'InitializeSynchronizationBarrier',
    'EnterSynchronizationBarrier', 'DeleteSynchronizationBarrier',
    'FindFirstFileExFromAppW', 'CreateDirectory2W', 'GetFileInformationByName',
    'GetSystemCpuSetInformation', 'SetThreadDescription', 'GetThreadDescription',
    'GetTempPath2W', 'GetTempPath2A',
    # user32
    'SetProcessDpiAwarenessContext', 'SetThreadDpiAwarenessContext', 'GetDpiForWindow',
    'GetDpiForSystem', 'GetSystemMetricsForDpi', 'AdjustWindowRectExForDpi',
    'EnableNonClientDpiScaling', 'GetPointerInfo', 'GetPointerType',
    'EnableMouseInPointer', 'RegisterPointerInputTarget', 'IsImmersiveProcess',
    'SetCoalescableTimer', 'GetDisplayAutoRotationPreferences',
    'SetDisplayAutoRotationPreferences', 'GetCurrentInputMessageSource',
    'GetAwarenessFromDpiAwarenessContext', 'SystemParametersInfoForDpi',
}


def check(dist):
    bundled = set()
    files = []
    for root, _, names in os.walk(dist):
        for n in names:
            bundled.add(n.lower())
            if n.lower().endswith(('.exe', '.dll', '.pyd')):
                files.append(os.path.join(root, n))

    problems = []
    for path in files:
        try:
            pe = pefile.PE(path, fast_load=True)
            pe.parse_data_directories(directories=[
                pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT']
            ])
        except pefile.PEFormatError:
            continue
        rel = os.path.relpath(path, dist)

        for entry in getattr(pe, 'DIRECTORY_ENTRY_IMPORT', []):
            dll = entry.dll.decode().lower()
            if dll in bundled:
                continue
            if dll.startswith('api-ms-win-crt-') or dll in ('ucrtbase.dll',
                'vcruntime140.dll', 'msvcp140.dll'):

                problems.append(f'{rel}: needs {dll}, which is not bundled')
            elif dll.startswith(('api-ms-win-', 'ext-ms-')) or dll in WIN8_PLUS_DLLS:
                problems.append(f'{rel}: needs {dll} (not in Windows 7)')
            else:
                for imp in entry.imports:
                    if imp.name is not None and imp.name.decode() in WIN8_PLUS_FUNCTIONS:
                        problems.append(f'{rel}: imports {imp.name.decode()} from {dll} '
                            '(not in Windows 7)'
                        )
    return files, problems


def main():
    dist = sys.argv[1]
    files, problems = check(dist)
    print(f'Checked {len(files)} executables / DLLs in {dist}')
    for p in problems:
        print(p)
    if problems:
        sys.exit(f'{len(problems)} problem(s) for Windows 7')
    print('No known Windows 7 problems')


if __name__ == '__main__':
    main()
