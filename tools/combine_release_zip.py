#!/usr/bin/env python3
"""Assemble the release zip: the all-in-one zip plus the Windows exe.

The zip built by tools/make_release_zip.py cannot contain the exe —
the exe is built by a different (Windows) job. The release job calls
this script to add chambogram.exe into the zip, so the download is one
file: extract it and double-click start-chambogram.bat.

Usage: python3 tools/combine_release_zip.py <zip> <exe> [output-path]
Default output: <zip> rewritten in place.
"""
import os
import shutil
import sys
import tempfile
import zipfile


def main(argv):
    zip_path, exe_path = argv[1], argv[2]
    out_path = argv[3] if len(argv) > 3 else zip_path
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if "chambogram/chambogram.exe" in names:
            print("exe already in zip; nothing to do")
            return 0
        bad = zf.testzip()
        if bad is not None:
            print(f"input zip is corrupt at {bad}")
            return 1
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    shutil.copyfile(zip_path, tmp)
    with zipfile.ZipFile(tmp, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe_path, "chambogram/chambogram.exe")
    with zipfile.ZipFile(tmp) as zf:
        bad = zf.testzip()
        count = len(zf.namelist())
    if bad is not None:
        print(f"output zip is corrupt at {bad}")
        return 1
    shutil.move(tmp, out_path)
    print(f"wrote {out_path} ({os.path.getsize(out_path)} bytes, "
          f"{count} files, integrity clean)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
