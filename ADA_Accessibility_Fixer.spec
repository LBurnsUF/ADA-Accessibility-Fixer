# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for ADA Accessibility Fixer

a = Analysis(
    ['fix_accessibility_gui.py'],
    pathex=[],
    binaries=[],
    datas=[('icon.ico', '.')],
    hiddenimports=[
        'fix_accessibility',
        'strip_and_tag',
        'page_remediation',
        'pdf_profile',
        'gui_theme',
        'pikepdf',
        'pikepdf._core',
        'lxml',
        'lxml.etree',
        'fitz',
        'PIL',
        'PIL.Image',
        'PIL.ImageTk',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ADA_Accessibility_Fixer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon='icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ADA_Accessibility_Fixer',
)
