"""Apply the reviewed built-in KernelSU changes to the pinned, clean upstream checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

PIN = "9041b5402c80bf9585a9daec89bccd8070370d80"
PATCH_DIR = Path(__file__).resolve().parents[1] / "patches/plain"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def verify_files(repo, files, phase):
    for name, hashes in files.items():
        digest = hashlib.sha256((repo / name).read_bytes()).hexdigest()
        if digest != hashes[phase]:
            raise ValueError(f"{phase} SHA-256 mismatch for {name}: {digest}")


def prepare(repo, lock):
    patch = PATCH_DIR / "9041b540-plain.patch"
    manifest = json.loads((PATCH_DIR / "9041b540-plain.json").read_bytes())
    if git(repo, "rev-parse", "HEAD").decode().strip() != PIN or manifest["commit"] != PIN:
        raise ValueError("expected official KernelSU commit " + PIN)
    if git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("KernelSU checkout must be clean before preparation")
    for key in ("commit", "git_count", "version"):
        if lock["kernelsu"][key] != manifest[key]:
            raise ValueError(f"KernelSU input lock differs from reviewed {key}")
    for key, value in manifest["manager"].items():
        if lock["manager"][key] != value:
            raise ValueError(f"manager input lock differs from reviewed {key}")
    if hashlib.sha256(patch.read_bytes()).hexdigest() != manifest["patch_sha256"]:
        raise ValueError("reviewed KernelSU patch SHA-256 mismatch")
    files = manifest["files"]
    verify_files(repo, files, "before")
    apply = ["apply", "--whitespace=error-all"]
    git(repo, *apply, "--check", str(patch))
    git(repo, *apply, str(patch))
    changed = set(git(repo, "diff", "--name-only", "-z", "HEAD").decode().split("\0")) - {""}
    if changed != set(files):
        raise ValueError("effective KernelSU diff does not match the reviewed file set")
    verify_files(repo, files, "after")
    repeat = subprocess.run(["git", "-C", str(repo), *apply, "--check", str(patch)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if repeat.returncode == 0:
        raise ValueError("the patch unexpectedly applies a second time")
    print(f"KernelSU {PIN[:12]} / {manifest['version']}: verified {len(files)} patched files; "
          "repeat application rejected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ksu", required=True, type=Path, help="clean official KernelSU checkout")
    parser.add_argument("--lock", default=Path("inputs.lock.json"), type=Path)
    args = parser.parse_args()
    try:
        prepare(args.ksu.resolve(), json.loads(args.lock.read_bytes()))
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"KernelSU preparation failed: {exc}\n")
