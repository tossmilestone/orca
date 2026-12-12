#!/usr/bin/env python3
"""Verify built Android APK: valid signature, zero com.pairip classes, SHA-256 checksum."""

from __future__ import annotations

import argparse
import glob
import hashlib
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

PAIRIP_MARKER = b"Lcom/pairip/"


def find_apksigner() -> str:
    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not android_home:
        raise RuntimeError("ANDROID_HOME / ANDROID_SDK_ROOT is not set")
    candidates = glob.glob(os.path.join(android_home, "build-tools", "*", "apksigner"))
    if not candidates:
        raise RuntimeError(f"apksigner not found under {android_home}/build-tools")

    def version_key(path: str) -> tuple[int, ...]:
        parts = re.findall(r"\d+", os.path.basename(os.path.dirname(path)))
        return tuple(int(p) for p in parts)

    return max(candidates, key=version_key)


def format_colon_hex(hex_str: str) -> str:
    clean = hex_str.strip().upper()
    return ":".join(clean[i : i + 2] for i in range(0, len(clean), 2))


def verify_signature(apk_path: Path) -> str:
    apksigner = find_apksigner()
    proc = subprocess.run(
        [apksigner, "verify", "--print-certs", str(apk_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    output = proc.stdout + "\n" + proc.stderr
    match = re.search(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]+)", output)
    if not match:
        match = re.search(r"V3\.0 Signer: certificate SHA-256 digest:\s*([0-9a-fA-F]+)", output)
    if not match:
        match = re.search(r"certificate SHA-256 digest:\s*([0-9a-fA-F]+)", output)
    if not match:
        raise RuntimeError(f"Could not parse signing certificate SHA-256 from apksigner:\n{output}")
    cert_sha256 = format_colon_hex(match.group(1))
    print(f"[ok] APK signature verified (SHA-256: {cert_sha256})")
    return cert_sha256


def verify_no_pairip(apk_path: Path) -> None:
    dex_count = 0
    with zipfile.ZipFile(apk_path, "r") as zf:
        for name in zf.namelist():
            if re.fullmatch(r"classes\d*\.dex", name):
                dex_count += 1
                data = zf.read(name)
                if PAIRIP_MARKER in data:
                    raise RuntimeError(
                        f"{apk_path} contains Google Play automatic-protection code "
                        f"(com.pairip) in {name}"
                    )
    if dex_count == 0:
        raise RuntimeError(f"{apk_path} contains no classes*.dex files")
    print(f"[ok] Checked {dex_count} DEX file(s): zero com.pairip classes found")


def write_checksum(apk_path: Path, checksum_path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with apk_path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            size += len(chunk)
            h.update(chunk)
    digest = h.hexdigest()
    checksum_path.write_text(f"{digest} *{apk_path.name}\n", encoding="utf-8")
    print(f"[ok] APK size={size} bytes, sha256={digest}")
    return size, digest


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify built APK and generate checksum")
    parser.add_argument("apk", help="Path to app-release.apk")
    parser.add_argument("--checksum-out", help="Output path for .sha256 file")
    args = parser.parse_args()

    apk_path = Path(args.apk).resolve()
    if not apk_path.is_file():
        raise FileNotFoundError(f"APK not found: {apk_path}")

    checksum_path = (
        Path(args.checksum_out).resolve()
        if args.checksum_out
        else apk_path.with_name(f"{apk_path.name}.sha256")
    )

    cert_sha256 = verify_signature(apk_path)
    verify_no_pairip(apk_path)
    size, digest = write_checksum(apk_path, checksum_path)

    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as f:
            f.write(f"bytes={size}\n")
            f.write(f"sha256={digest}\n")
            f.write(f"cert_sha256={cert_sha256}\n")
            f.write(f"checksum={checksum_path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
