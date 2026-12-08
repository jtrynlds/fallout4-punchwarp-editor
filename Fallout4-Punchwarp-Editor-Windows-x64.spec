# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

version = (0, 3, 0, 0)
product = 'Fallout 4 Warp Editor'
exe_name = 'Fallout4-Punchwarp-Editor-Windows-x64'
version_text = '.'.join(map(str, version[:3]))
details = {
    'ProductName': product,
    'FileDescription': product,
    'InternalName': exe_name,
    'OriginalFilename': exe_name + '.exe',
    'ProductVersion': version_text,
    'FileVersion': version_text,
}
file_version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=version, prodvers=version, mask=0x3f, flags=0,
                      OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable('040904B0', [StringStruct(k, v) for k, v in details.items()])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])]),
    ],
)

a = Analysis(
    ['Punchwarp Editor.pyw'],
    pathex=[],
    binaries=[],
    datas=[('route-presets.json', '.'), ('loadwarp-doors.json', '.'), ('warp-editor.ico', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=exe_name,
    icon='warp-editor.ico',
    version=file_version,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
