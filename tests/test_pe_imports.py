"""The Windows file tree check (#231): every DLL a shipped binary imports is
shipped too, or is part of Windows."""
import struct
from pathlib import Path

import pytest

import pe_imports

IMAGE_BASE_RVA = 0x1000


def _pe(imports: list[str], delay: list[str] | None = None, pe32plus: bool = True) -> bytes:
    """A minimal PE image with one section holding the import (and delay-import)
    directories: enough for the import table reader, not for Windows."""
    delay = delay or []
    section_offset = 0x200
    # import descriptors (20 bytes each, zero-terminated), then the names
    descriptors_size = 20 * (len(imports) + 1)
    delay_size = 32 * (len(delay) + 1)
    names_start = descriptors_size + delay_size
    blob_names = b""
    name_rvas: list[int] = []
    for name in [*imports, *delay]:
        name_rvas.append(IMAGE_BASE_RVA + names_start + len(blob_names))
        blob_names += name.encode() + b"\0"
    descriptors = b"".join(struct.pack("<5I", 0, 0, 0, rva, 0)
                           for rva in name_rvas[:len(imports)]) + bytes(20)
    delay_descriptors = b"".join(struct.pack("<8I", 1, rva, 0, 0, 0, 0, 0, 0)
                                 for rva in name_rvas[len(imports):]) + bytes(32)
    section = descriptors + delay_descriptors + blob_names
    section += bytes(-len(section) % 0x200)

    magic, directories_at = (0x20B, 112) if pe32plus else (0x10B, 96)
    optional = bytearray(directories_at + 16 * 8)
    struct.pack_into("<H", optional, 0, magic)
    struct.pack_into("<I", optional, directories_at - 4, 16)  # NumberOfRvaAndSizes
    struct.pack_into("<II", optional, directories_at + 1 * 8, IMAGE_BASE_RVA, descriptors_size)
    if delay:
        struct.pack_into("<II", optional, directories_at + 13 * 8,
                         IMAGE_BASE_RVA + descriptors_size, delay_size)
    coff = struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, len(optional), 0x2022)
    header = bytearray(0x40)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, 0x40)
    section_header = struct.pack("<8sIIIIIIHHI", b".idata", len(section), IMAGE_BASE_RVA,
                                 len(section), section_offset, 0, 0, 0, 0, 0)
    image = bytes(header) + b"PE\0\0" + coff + bytes(optional) + section_header
    return image + bytes(section_offset - len(image)) + section


def test_reads_the_imported_dll_names(tmp_path: Path) -> None:
    dll = tmp_path / "libbluray-4.dll"
    dll.write_bytes(_pe(["KERNEL32.dll", "libxml2-16.dll", "libfreetype-6.dll"]))
    assert pe_imports.imports(dll) == ["KERNEL32.dll", "libxml2-16.dll", "libfreetype-6.dll"]


def test_reads_a_32_bit_image_too(tmp_path: Path) -> None:
    dll = tmp_path / "a.dll"
    dll.write_bytes(_pe(["msvcrt.dll"], pe32plus=False))
    assert pe_imports.imports(dll) == ["msvcrt.dll"]


def test_delay_loaded_dlls_are_not_required(tmp_path: Path) -> None:
    """Windows loads them only on first call: ffmpeg delay-loads GPU runtimes
    that are present only with the matching driver."""
    exe = tmp_path / "ffmpeg.exe"
    exe.write_bytes(_pe(["KERNEL32.dll"], delay=["nvcuda.dll"]))
    assert pe_imports.imports(exe) == ["KERNEL32.dll"]


def test_not_a_pe_file_is_an_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.dll"
    bad.write_bytes(b"not a dll")
    with pytest.raises(ValueError, match=r"bad\.dll"):
        pe_imports.imports(bad)


def test_missing_lists_what_is_neither_shipped_nor_windows(tmp_path: Path) -> None:
    (tmp_path / "dll").mkdir()
    (tmp_path / "bin").mkdir()
    (tmp_path / "dll" / "libbluray-4.dll").write_bytes(
        _pe(["KERNEL32.dll", "libxml2-16.dll", "libfreetype-6.dll",
             "api-ms-win-crt-runtime-l1-1-0.dll"]))
    # names compare case-insensitively, as on Windows
    (tmp_path / "dll" / "LIBXML2-16.DLL").write_bytes(_pe(["kernel32.DLL"]))
    (tmp_path / "bin" / "ffmpeg.exe").write_bytes(_pe(["KERNEL32.dll", "bcrypt.dll"]))
    missing = pe_imports.missing([tmp_path / "dll", tmp_path / "bin"])
    assert missing == {"libfreetype-6.dll": ["libbluray-4.dll"]}


def test_a_folder_sees_only_its_own_dlls_and_the_listed_ones(tmp_path: Path) -> None:
    """python\\ does not find what is in dll\\ by itself: each folder is checked
    against itself, the folders given as search path, and Windows."""
    (tmp_path / "python").mkdir()
    (tmp_path / "dll").mkdir()
    (tmp_path / "python" / "python314.dll").write_bytes(_pe(["libffi-8.dll"]))
    (tmp_path / "dll" / "libffi-8.dll").write_bytes(_pe(["KERNEL32.dll"]))
    assert pe_imports.missing([tmp_path / "python"]) == {"libffi-8.dll": ["python314.dll"]}
    assert pe_imports.missing([tmp_path / "python"], search=[tmp_path / "dll"]) == {}


def test_main_reports_and_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.dll").write_bytes(_pe(["libnope-1.dll"]))
    assert pe_imports.main([str(tmp_path)]) == 1
    assert "libnope-1.dll (needed by a.dll)" in capsys.readouterr().err
    (tmp_path / "libnope-1.dll").write_bytes(_pe(["KERNEL32.dll"]))
    assert pe_imports.main([str(tmp_path)]) == 0


def test_closure_takes_only_what_the_roots_need(tmp_path: Path) -> None:
    (tmp_path / "libbluray-4.dll").write_bytes(_pe(["KERNEL32.dll", "libxml2-16.dll"]))
    (tmp_path / "libxml2-16.dll").write_bytes(_pe(["zlib1.dll", "bcrypt.dll"]))
    (tmp_path / "zlib1.dll").write_bytes(_pe(["KERNEL32.dll"]))
    # in the same package as a needed one, needed by nothing
    (tmp_path / "libharfbuzz-gobject-0.dll").write_bytes(_pe(["libglib-2.0-0.dll"]))
    found = pe_imports.closure(["LIBBLURAY-4.dll"], tmp_path)
    assert [p.name for p in found] == ["libbluray-4.dll", "libxml2-16.dll", "zlib1.dll"]


def test_closure_fails_on_a_dll_the_pool_lacks(tmp_path: Path) -> None:
    (tmp_path / "libdvdread-8.dll").write_bytes(_pe(["libdvdcss-2.dll"]))
    with pytest.raises(FileNotFoundError, match=r"libdvdcss-2\.dll.*libdvdread-8\.dll"):
        pe_imports.closure(["libdvdread-8.dll"], tmp_path)


def test_main_closure_prints_the_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.dll").write_bytes(_pe(["b.dll"]))
    (tmp_path / "b.dll").write_bytes(_pe(["KERNEL32.dll"]))
    assert pe_imports.main(["--closure", str(tmp_path), "a.dll"]) == 0
    assert capsys.readouterr().out.split() == [str(tmp_path / "a.dll"), str(tmp_path / "b.dll")]
