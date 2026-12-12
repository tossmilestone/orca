#!/usr/bin/env python3
"""Apply Play-free Android fork patches to an Orca checkout.

Idempotent: safe to run on both a fresh upstream checkout and an already-patched tree.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

STUB_KT = """\
package expo.modules.orcaplaystorepresence

import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

// Fork patch: Google Play Store installation/presence checks are disabled so
// the app works independently of Google Play and updates from fork releases.
class OrcaPlayStorePresenceModule : Module() {
  override fun definition() = ModuleDefinition {
    Name("OrcaPlayStorePresence")

    Function("isPlayStoreInstalled") { false }

    Function("isInstalledByPlayStore") { false }
  }
}
"""

CLEAN_MANIFEST = '<manifest xmlns:android="http://schemas.android.com/apk/res/android" />\n'


def write_if_changed(path: Path, content: str) -> None:
    prev = path.read_text(encoding="utf-8") if path.exists() else None
    if prev == content:
        print(f"[unchanged] {path}")
        return
    path.write_text(content, encoding="utf-8")
    print(f"[patched]   {path}")


def patch_file(path: Path, *, required: bool, transform) -> None:
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Required file not found: {path}")
        print(f"[skipped]   {path} (not present)")
        return
    prev = path.read_text(encoding="utf-8")
    next_content = transform(prev)
    write_if_changed(path, next_content)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Play-free Android patches to Orca")
    parser.add_argument("--root", default=".", help="Path to Orca repository root")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "tossmilestone/orca"),
        help="Target fork repository in owner/name format",
    )
    args = parser.parse_args()

    root = Path(args.root).resolve()
    repo = args.repo.strip()
    if not re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        raise ValueError(f"Invalid --repo value: {repo!r}")

    print(f"Applying Play-free Android fork patch in {root} for repo {repo}")

    # 1. Disable native Google Play Store presence / installer package verification.
    kt_path = (
        root
        / "mobile/modules/orca-play-store-presence/android/src/main/java"
        / "expo/modules/orcaplaystorepresence/OrcaPlayStorePresenceModule.kt"
    )
    if kt_path.exists():
        write_if_changed(kt_path, STUB_KT)
    else:
        print(f"[skipped]   {kt_path} (not present)")

    # 2. Remove com.android.vending package visibility query from module manifest.
    manifest_path = (
        root / "mobile/modules/orca-play-store-presence/android/src/main/AndroidManifest.xml"
    )
    if manifest_path.exists():
        write_if_changed(manifest_path, CLEAN_MANIFEST)
    else:
        print(f"[skipped]   {manifest_path} (not present)")

    # 3. Force isGooglePlayInstall = false in mobile/src/app-update/app-update-runtime.ts.
    def patch_app_update_runtime(src: str) -> str:
        out = re.sub(
            r"^import\s+\{\s*OrcaPlayStorePresence\s*\}\s+from\s+['\"][^'\"]+['\"]\r?\n",
            "",
            src,
            flags=re.MULTILINE,
        )
        out = re.sub(
            r"export const isGooglePlayInstall\s*=\s*[\s\S]*?(?=\r?\n\r?\n)",
            "export const isGooglePlayInstall = false",
            out,
            count=1,
        )
        if "export const isGooglePlayInstall = false" not in out:
            raise RuntimeError("Could not locate isGooglePlayInstall in app-update-runtime.ts")
        return out

    patch_file(
        root / "mobile/src/app-update/app-update-runtime.ts",
        required=True,
        transform=patch_app_update_runtime,
    )

    # 4. Force playStoreAvailable = false in mobile/src/app-move/app-move-gate.ts (if present).
    def patch_app_move_gate(src: str) -> str:
        out = re.sub(
            r"^import\s+\{\s*OrcaPlayStorePresence\s*\}\s+from\s+['\"][^'\"]+['\"]\r?\n",
            "",
            src,
            flags=re.MULTILINE,
        )
        out = re.sub(
            r"export const playStoreAvailable:\s*boolean\s*=\s*[\s\S]*?(?=\r?\n\r?\n)",
            "export const playStoreAvailable: boolean = false",
            out,
            count=1,
        )
        return out

    patch_file(
        root / "mobile/src/app-move/app-move-gate.ts",
        required=False,
        transform=patch_app_move_gate,
    )

    # 5. Point in-app GitHub Release update checker to this fork repo.
    def patch_update_source(src: str) -> str:
        out = re.sub(
            r"(const\s+REPO_API\s*=\s*['\"])https://api\.github\.com/repos/[^'\"]+(['\"])",
            rf"\g<1>https://api.github.com/repos/{repo}\g<2>",
            src,
            count=1,
        )
        if f"https://api.github.com/repos/{repo}" not in out:
            raise RuntimeError("Could not update REPO_API in github-release-update-source.ts")
        return out

    patch_file(
        root / "mobile/src/app-update/github-release-update-source.ts",
        required=True,
        transform=patch_update_source,
    )

    # 6. Point fallback GitHub Releases URLs to this fork repo.
    def patch_protocol_block(src: str) -> str:
        return re.sub(
            r"(const\s+RELEASES_URL\s*=\s*['\"])https://github\.com/[^'\"]+/releases(['\"])",
            rf"\g<1>https://github.com/{repo}/releases\g<2>",
            src,
            count=1,
        )

    patch_file(
        root / "mobile/src/components/host-connection/ProtocolBlockScreen.tsx",
        required=False,
        transform=patch_protocol_block,
    )

    def patch_new_app_download(src: str) -> str:
        return re.sub(
            r"(const\s+RELEASES_PAGE_URL\s*=\s*['\"])https://github\.com/[^'\"]+/releases(['\"])",
            rf"\g<1>https://github.com/{repo}/releases\g<2>",
            src,
            count=1,
        )

    patch_file(
        root / "mobile/src/app-move/new-app-download.ts",
        required=False,
        transform=patch_new_app_download,
    )

    print("Play-free Android fork patch applied successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
