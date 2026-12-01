"""Record the exact inputs, verify a clean patch round-trip, and retain the A67 module release."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

PLATFORM = Path("kernel_workspace/kernel_platform")
COMMON = PLATFORM / "common"
KSU = PLATFORM / "KernelSU"
OUT = Path("artifacts")
COMMON_TRACKED = {"Makefile", "BUILD.bazel", "drivers/Kconfig", "drivers/Makefile", "scripts/Makefile.vmlinux"}
COMMON_ADDED = {"drivers/kernelsu", "certs/plk110_stock.pem", "arch/arm64/configs/plk110_stock.fragment"}


def git(repo, *args, env=None, data=None):
    return subprocess.run(["git", "-C", str(repo), *args], env=env, input=data,
                          stdout=subprocess.PIPE, check=True).stdout


def names(raw):
    return {item for item in raw.decode().split("\0") if item}


def hash_input(path):
    if path.is_symlink():
        data = ("symlink:" + os.readlink(path).replace("\\", "/")).encode()
    elif path.is_file():
        data = path.read_bytes()
    elif not path.exists():
        return None
    else:
        raise RuntimeError(f"Unexpected build input type: {path}")
    return hashlib.sha256(data).hexdigest()


def export_common_patch():
    changed = names(git(COMMON, "diff", "HEAD", "--name-only", "-z"))
    extra = names(git(COMMON, "ls-files", "--others", "--exclude-standard", "-z"))
    if changed != COMMON_TRACKED or not COMMON_ADDED.issuperset(extra):
        raise RuntimeError(f"Unexpected A67 edits: tracked={sorted(changed)}, extra={sorted(extra)}")
    for path in COMMON_ADDED:
        if not (COMMON / path).exists():
            raise RuntimeError(f"Missing expected build input: {path}")
    link = COMMON / "drivers/kernelsu"
    if not link.is_symlink() or link.resolve() != (KSU / "kernel").resolve():
        raise RuntimeError("KernelSU driver link does not point to the pinned checkout")
    config = (COMMON / "arch/arm64/configs/plk110_stock.fragment").read_bytes()
    expected = b'CONFIG_SYSTEM_TRUSTED_KEYS="certs/plk110_stock.pem"\n' + Path(
        "baselines/PLK110_A67_plain.config.additions").read_bytes()
    if config != expected:
        raise RuntimeError("Post-defconfig fragment differs from the approved settings")
    with tempfile.TemporaryDirectory() as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch).resolve() / "index"))
        git(COMMON, "read-tree", "HEAD", env=env)
        git(COMMON, "add", "-f", "--", *sorted(COMMON_TRACKED | COMMON_ADDED), env=env)
        target = git(COMMON, "write-tree", env=env)
        patch = git(COMMON, "diff", "--cached", "--binary", "--full-index", "HEAD", env=env)
        (OUT / "COMMON_BUILD_ADAPTATIONS.patch").write_bytes(patch)
        git(COMMON, "read-tree", "HEAD", env=env)
        git(COMMON, "apply", "--cached", "--whitespace=error", "-", env=env, data=patch)
        if git(COMMON, "write-tree", env=env) != target:
            raise RuntimeError("A67 patch round-trip changed the target tree")
        duplicate = subprocess.run(["git", "-C", str(COMMON), "apply", "--cached", "--check", "-"],
                                   input=patch, env=env, capture_output=True)
        if not duplicate.returncode:
            raise RuntimeError("A67 patch unexpectedly accepts repeated application")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("phase", choices=["record", "verify"])
    args = cli.parse_args()
    record = OUT / "SOURCE_STATE.json"
    if args.phase == "verify":
        original = json.loads(record.read_text())["sha256"]
        changed = [path for path, value in original.items() if hash_input(Path(path)) != value]
        if changed:
            raise RuntimeError(f"Source changed across build: {changed[:10]}")
        return
    export_common_patch()
    native = names(git(COMMON, "ls-files", "-z", "--", "security/selinux"))
    driver = names(git(KSU, "ls-files", "-z", "--", "kernel", "uapi"))
    driver |= names(git(KSU, "ls-files", "--others", "--exclude-standard", "-z", "--", "kernel", "uapi"))
    if not native or not driver:
        raise RuntimeError("Expected full A67 SELinux and KernelSU source trees")
    paths = {COMMON / p for p in COMMON_TRACKED | COMMON_ADDED | native} | {KSU / p for p in driver}
    paths.update([Path("inputs.lock.json"), Path("baselines/PLK110_A67_plain.config.additions"),
                  PLATFORM / "build/kernel/kleaf/impl/stamp.bzl"])
    record.write_text(json.dumps({"sha256": {p.as_posix(): hash_input(p) for p in sorted(paths)}},
                                 indent=2) + "\n")
    (OUT / "KERNELSU_EFFECTIVE.patch").write_bytes(git(KSU, "diff", "--binary", "HEAD"))
    (OUT / "KLEAF_STAMP_ADAPTATION.patch").write_bytes(
        git("kernel_workspace", "diff", "--", "kernel_platform/build/kernel/kleaf/impl/stamp.bzl"))
    # The A67 modules require the original SCM release. Preserve a full patch and real IKCONFIG.
    git(COMMON, "update-index", "--assume-unchanged", "--", *sorted(COMMON_TRACKED))
    if git(COMMON, "status", "-uno", "--porcelain").strip():
        raise RuntimeError("Unexpected tracked edits during A67 SCM stamping")


if __name__ == "__main__":
    main()
