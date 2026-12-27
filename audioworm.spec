# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-folder build specification for Audioworm."""

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = [
    ("assets", "assets"),
    ("models/zonos3", "models/zonos3"),
    ("models/checksums.json", "models"),
    ("bin/checksums.json", "bin"),
    ("LICENSE", "."),
    ("LICENSES", "LICENSES"),
    ("THIRD_PARTY_LICENSES.txt", "."),
]
if Path("models/nllb200").is_dir():
    datas.append(("models/nllb200", "models/nllb200"))
datas += collect_data_files("pysbd")

# Keep delvewheel DLLs (e.g. vcomp140-*.dll) inside sentencepiece.libs verbatim
# so PyInstaller's binary deduplication cannot break _sentencepiece.
_sp_spec = importlib.util.find_spec("sentencepiece")
if _sp_spec and _sp_spec.origin:
    _sp_libs = Path(_sp_spec.origin).resolve().parent.parent / "sentencepiece.libs"
    if _sp_libs.is_dir():
        for _dll in _sp_libs.glob("*.dll"):
            datas.append((str(_dll), "sentencepiece.libs"))

binaries = [("bin/zonos3-worker.exe", "bin")]
binaries += collect_dynamic_libs("pypdfium2")
binaries += collect_dynamic_libs("soundfile")
binaries += collect_dynamic_libs("ctranslate2")

hiddenimports = [
    "app.core.paths",
    "app.core.worker_pool",
    "app.core.pdf_import",
    "app.core.epub_import",
    "app.core.audio_import",
    "app.core.generator",
    "app.core.casting",
    "app.core.pronunciation",
    "app.core.languages",
    "app.core.translator",
    "app.core.translation_job",
    "app.core.zonos3_engine",
    "app.core.tts_engine",
    "app.ui.chapter_row",
    "app.ui.chapters_page",
    "app.ui.edit_book_dialog",
    "app.ui.import_audio_dialog",
    "app.ui.pronunciation_dialog",
    "app.ui.translate_dialog",
    "ctranslate2",
    "sentencepiece",
    "mutagen",
    "mutagen.id3",
    "mutagen.mp3",
    "mutagen.mp4",
    "pypdf",
    "pypdfium2",
]

excludes = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtLocation",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebSockets",
    "PySide6.QtHttpServer",
    "pytest",
    "ruff",
    "black",
    "pip_audit",
    "requests",
    "urllib3",
    "tkinter",
]

a = Analysis(
    ["app/main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# Trim unused Qt software renderer, QML/Quick runtime (not imported by Widgets/Multimedia),
# unused offline TLS/network-information plugins, and non-English Qt translation files.
_DROP_BINARY_NAMES = frozenset(
    {
        "opengl32sw.dll",
        "qt6quick.dll",
        "qt6qml.dll",
        "qt6qmlmodels.dll",
        "qt6qmlmeta.dll",
        "qt6qmlworkerscript.dll",
        "qt6opengl.dll",
        "qopensslbackend.dll",
        "qschannelbackend.dll",
        "qcertonlybackend.dll",
        "qnetworklistmanager.dll",
    }
)
a.binaries = [
    entry
    for entry in a.binaries
    if Path(entry[0]).name.lower() not in _DROP_BINARY_NAMES
]
a.datas = [
    entry
    for entry in a.datas
    if "pyside6/translations/" not in entry[0].replace("\\", "/").lower()
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Audioworm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/logo.ico",
    version="installer/version_info.txt",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Audioworm",
)
