#!/usr/bin/env python3
"""Sync target fork branch with upstream main via real 2-parent merge commit on GitHub.

Uses GitHub's Git Data API so:
- Zero full-history cloning is needed (even for multi-GB upstream repos).
- The resulting commit has parents [fork_head, upstream_head], so GitHub shows
  "0 commits behind upstream" and preserves full upstream commit history.
- .github/workflows and .github/fork-android subtrees are atomically preserved
  from fork_head (never bringing upstream's workflows into the fork).
- Play-free Android patches are re-applied cleanly to the latest upstream files
  with zero merge conflicts.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PATCH_FILES = [
    "mobile/modules/orca-play-store-presence/android/src/main/java/expo/modules/orcaplaystorepresence/OrcaPlayStorePresenceModule.kt",
    "mobile/modules/orca-play-store-presence/android/src/main/AndroidManifest.xml",
    "mobile/src/app-update/app-update-runtime.ts",
    "mobile/src/app-move/app-move-gate.ts",
    "mobile/src/app-update/github-release-update-source.ts",
    "mobile/src/components/host-connection/ProtocolBlockScreen.tsx",
    "mobile/src/app-move/new-app-download.ts",
]


class GitHubClient:
    def __init__(self, token: str) -> None:
        self.token = token

    def request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict | None = None,
        allow_unauth_fallback: bool = False,
        allow_404: bool = False,
    ):
        url = f"https://api.github.com/{path.lstrip('/')}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        base_headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "orca-fork-sync-script",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data is not None:
            base_headers["Content-Type"] = "application/json"

        attempts = [True, False] if (allow_unauth_fallback and method == "GET") else [True]
        for use_auth in attempts:
            headers = dict(base_headers)
            if use_auth and self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read().decode("utf-8")
                    return resp.status, (json.loads(raw) if raw else None)
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 404 and allow_404:
                    return 404, None
                if exc.code in (401, 403) and use_auth and allow_unauth_fallback:
                    continue
                raise RuntimeError(
                    f"GitHub API {method} {path} failed with HTTP {exc.code}: {err_body}"
                ) from exc
        return 404, None


def get_subtree_sha(gh: GitHubClient, repo: str, tree_sha: str, name: str) -> str:
    _, tree = gh.request(f"repos/{repo}/git/trees/{tree_sha}")
    for entry in tree.get("tree", []):
        if entry.get("path") == name and entry.get("type") == "tree":
            return entry["sha"]
    raise RuntimeError(f"Subtree {name!r} not found in tree {tree_sha}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create real 2-parent merge commit syncing upstream")
    parser.add_argument("--upstream", default="stablyai/orca", help="Upstream owner/repo")
    parser.add_argument("--upstream-branch", default="main", help="Upstream branch")
    parser.add_argument(
        "--target",
        default=os.environ.get("GITHUB_REPOSITORY", "tossmilestone/orca"),
        help="Target fork owner/repo",
    )
    parser.add_argument("--target-branch", default="main", help="Target fork branch")
    parser.add_argument(
        "--apply-patch",
        default=str(Path(__file__).resolve().with_name("apply-patch.py")),
        help="Path to apply-patch.py",
    )
    args = parser.parse_args()

    token = os.environ.get("SYNC_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        raise RuntimeError("Missing SYNC_TOKEN / GH_TOKEN / GITHUB_TOKEN environment variable")

    gh = GitHubClient(token)

    # 1. Resolve upstream HEAD commit & root tree.
    _, up_commit = gh.request(
        f"repos/{args.upstream}/commits/{urllib.parse.quote(args.upstream_branch, safe='')}",
        allow_unauth_fallback=True,
    )
    upstream_sha = up_commit["sha"]
    upstream_tree_sha = up_commit["commit"]["tree"]["sha"]
    print(f"Upstream {args.upstream}:{args.upstream_branch} is at {upstream_sha}")

    # 2. Resolve target fork branch HEAD commit & root tree.
    _, ref_obj = gh.request(
        f"repos/{args.target}/git/refs/heads/{urllib.parse.quote(args.target_branch, safe='')}"
    )
    head_sha = ref_obj["object"]["sha"]
    _, head_commit = gh.request(f"repos/{args.target}/git/commits/{head_sha}")
    head_tree_sha = head_commit["tree"]["sha"]
    print(f"Target   {args.target}:{args.target_branch} is at {head_sha}")

    # 3. Check if upstream_sha is already an ancestor of head_sha.
    parent_shas = [p["sha"] for p in head_commit.get("parents", [])]
    if head_sha == upstream_sha or upstream_sha in parent_shas:
        print(f"Already up to date with {args.upstream}@{upstream_sha[:12]} (0 behind).")
        return 0

    upstream_owner = args.upstream.split("/", 1)[0]
    status, cmp_obj = gh.request(
        f"repos/{args.target}/compare/{upstream_owner}:{upstream_sha}...{head_sha}",
        allow_404=True,
    )
    if status == 200 and cmp_obj and cmp_obj.get("behind_by", 1) == 0:
        print(
            f"Already up to date with {args.upstream}@{upstream_sha[:12]} "
            f"(status={cmp_obj.get('status')}, behind_by=0)."
        )
        return 0

    # 4. Extract our preserved .github/workflows and .github/fork-android tree SHAs from head_commit.
    head_github_sha = get_subtree_sha(gh, args.target, head_tree_sha, ".github")
    head_wf_sha = get_subtree_sha(gh, args.target, head_github_sha, "workflows")
    head_fa_sha = get_subtree_sha(gh, args.target, head_github_sha, "fork-android")
    print(f"Preserving .github/workflows={head_wf_sha[:12]} .github/fork-android={head_fa_sha[:12]}")

    # 5. Fetch the small set of patch target files from upstream_sha and apply apply-patch.py.
    patched_entries: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="orca-patch-") as tmp:
        tmp_root = Path(tmp)
        fetched_paths: list[str] = []
        for rel_path in PATCH_FILES:
            st, content_obj = gh.request(
                f"repos/{args.upstream}/contents/{rel_path}?ref={upstream_sha}",
                allow_unauth_fallback=True,
                allow_404=True,
            )
            if st == 404 or not content_obj:
                print(f"[upstream missing] {rel_path}")
                continue
            raw_bytes = base64.b64decode(content_obj["content"])
            dest = tmp_root / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw_bytes)
            fetched_paths.append(rel_path)

        subprocess.run(
            [sys.executable, args.apply_patch, "--root", str(tmp_root), "--repo", args.target],
            check=True,
        )

        for rel_path in fetched_paths:
            patched_text = (tmp_root / rel_path).read_text(encoding="utf-8")
            patched_entries.append(
                {
                    "path": rel_path,
                    "mode": "100644",
                    "type": "blob",
                    "content": patched_text,
                }
            )

    # 6. Build the merged tree on top of upstream_tree_sha.
    tree_entries = [
        {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": head_wf_sha},
        {"path": ".github/fork-android", "mode": "040000", "type": "tree", "sha": head_fa_sha},
        *patched_entries,
    ]
    _, new_tree = gh.request(
        f"repos/{args.target}/git/trees",
        method="POST",
        body={"base_tree": upstream_tree_sha, "tree": tree_entries},
    )
    new_tree_sha = new_tree["sha"]

    # Safety assert: verify .github/workflows tree SHA is strictly unchanged.
    res_github_sha = get_subtree_sha(gh, args.target, new_tree_sha, ".github")
    res_wf_sha = get_subtree_sha(gh, args.target, res_github_sha, "workflows")
    if res_wf_sha != head_wf_sha:
        raise RuntimeError(
            f"Safety check failed: .github/workflows tree changed ({head_wf_sha} -> {res_wf_sha})"
        )
    print(f"Created merged tree {new_tree_sha[:12]} (.github/workflows verified unchanged).")

    # 7. Create genuine 2-parent merge commit [head_sha, upstream_sha].
    commit_body = {
        "message": (
            f"Merge upstream {args.upstream}@{upstream_sha[:12]}\n\n"
            f"Automated sync preserving Play-free Android fork patches and fork workflows."
        ),
        "tree": new_tree_sha,
        "parents": [head_sha, upstream_sha],
        "author": {
            "name": "github-actions[bot]",
            "email": "41898282+github-actions[bot]@users.noreply.github.com",
        },
        "committer": {
            "name": "github-actions[bot]",
            "email": "41898282+github-actions[bot]@users.noreply.github.com",
        },
    }
    _, new_commit = gh.request(
        f"repos/{args.target}/git/commits",
        method="POST",
        body=commit_body,
    )
    new_commit_sha = new_commit["sha"]
    print(f"Created 2-parent merge commit {new_commit_sha}")

    # 8. Advance target branch ref.
    gh.request(
        f"repos/{args.target}/git/refs/heads/{urllib.parse.quote(args.target_branch, safe='')}",
        method="PATCH",
        body={"sha": new_commit_sha, "force": False},
    )
    print(f"Updated {args.target}:{args.target_branch} -> {new_commit_sha} (0 commits behind upstream).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
