#!/usr/bin/env python3
"""Build the ChamboGram all-in-one release zip (chambogram.zip).

Used by .github/workflows/build-release.yml and by local dry-runs, so
both produce the same zip. Layout matches the delivered
chambogram-fea85f3.zip: everything under one top-level `chambogram/`
folder (app source, docs, start files, config examples, tests, icon).

Excluded: .git, .github (workflow files are repo machinery, not part of
the download), tools/ (build machinery), data/ (live database — never
shipped), __pycache__ / *.pyc, dist/ and build/ (packaging output).

Usage: python3 tools/make_release_zip.py [output-path]
Default output: chambogram.zip in the current directory.
"""
import os
import sys
import zipfile

EXCLUDE_DIRS = {".git", ".github", "data", "__pycache__", "dist", "build",
                "tools"}
EXCLUDE_SUFFIXES = (".pyc",)


def should_include(relpath):
    parts = relpath.split(os.sep)
    if any(p in EXCLUDE_DIRS for p in parts):
        return False
    return not relpath.endswith(EXCLUDE_SUFFIXES)


def build(repo_root, out_path):
    # The workflow runs this with the output inside the tree
    # (chambogram.zip at the repo root). The output file is created
    # before the walk, so it must be excluded explicitly — otherwise
    # the zip swallows itself and grows without bound.
    out_abs = os.path.abspath(out_path)
    count = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(repo_root):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in EXCLUDE_DIRS)
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                if os.path.abspath(full) == out_abs:
                    continue
                rel = os.path.relpath(full, repo_root)
                if not should_include(rel):
                    continue
                arc = os.path.join("chambogram", rel).replace(os.sep, "/")
                zf.write(full, arc)
                count += 1
    return count


def main(argv):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_path = argv[1] if len(argv) > 1 else os.path.join(os.getcwd(),
                                                         "chambogram.zip")
    count = build(repo_root, out_path)
    with zipfile.ZipFile(out_path) as zf:
        bad = zf.testzip()
    size = os.path.getsize(out_path)
    print(f"wrote {out_path} ({size} bytes, {count} files, "
          f"integrity={'clean' if bad is None else 'BAD: ' + bad})")
    return 0 if bad is None else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
