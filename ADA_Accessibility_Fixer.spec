# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for ADA Accessibility Fixer

import glob, os
from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

pikepdf_datas, pikepdf_binaries, pikepdf_hiddenimports = collect_all('pikepdf')

# lxml .pyd files must be explicitly collected
_lxml_dir = os.path.join(os.path.dirname(pikepdf_datas[0][0] if pikepdf_datas else ''),
                          '..', 'lxml')
_lxml_dir = os.path.normpath(os.path.join(
    os.path.dirname(os.__file__), '..', 'lib', 'site-packages', 'lxml'))
lxml_binaries = [(p, 'lxml') for p in glob.glob(os.path.join(
    os.path.dirname(__import__('lxml').__file__), '*.pyd'))]

a = Analysis(
    ['fix_accessibility_gui.py'],
    pathex=[],
    binaries=lxml_binaries + pikepdf_binaries,
    datas=[('icon.ico', '.')] + pikepdf_datas,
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
        'lxml._elementpath',
        'lxml.builder',
        'lxml.objectify',
        'lxml.sax',
        'fitz',
        'PIL',
        'PIL.Image',
        'PIL.ImageTk',
    ] + pikepdf_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pandas', 'numpy', 'scipy', 'matplotlib'],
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
