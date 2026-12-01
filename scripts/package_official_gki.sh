#!/bin/bash
set -euo pipefail
python3 - <<'PY'
import json
from pathlib import Path
for name in ('VERDICT.json', 'OFFICIAL_IMAGE_GATE.json'):
    assert json.loads((Path('artifacts') / name).read_text())['passed'] is True, name
PY

git clone --filter=blob:none --no-checkout --depth=1 --branch master \
  https://github.com/Numbersf/AnyKernel3.git AnyKernelSource
git -C AnyKernelSource fetch --depth=1 origin "$ANYKERNEL_COMMIT"
git -C AnyKernelSource checkout --detach "$ANYKERNEL_COMMIT"
test "$(git -C AnyKernelSource rev-parse HEAD)" = "$ANYKERNEL_COMMIT"
mkdir AnyKernel3
git -C AnyKernelSource archive HEAD | tar -x -C AnyKernel3
cp artifacts/Image AnyKernel3/Image
sed -i 's/^kernel.string=.*/kernel.string=PLK110 A67 KernelSU/' AnyKernel3/anykernel.sh
sed -i 's/^do.devicecheck=.*/do.devicecheck=1/' AnyKernel3/anykernel.sh
sed -i 's/^device.name1=.*/device.name1=PLK110/' AnyKernel3/anykernel.sh
sed -i 's/^device.name2=.*/device.name2=OP60FFL1/' AnyKernel3/anykernel.sh
sed -i 's/^PATCH_VBMETA_FLAG=.*/PATCH_VBMETA_FLAG=0/' AnyKernel3/anykernel.sh
python3 - <<'PY_INSTALLER'
from pathlib import Path
path = Path("AnyKernel3/anykernel.sh")
text = path.read_text(encoding="utf-8")
marker = "\n# =============\n# SUSFS 模块安装\n"
if text.count(marker) != 1:
    raise SystemExit("Unexpected installer layout at pinned AnyKernel commit")
installer = text.split(marker, 1)[0].rstrip()
if not installer.endswith('    flash_boot\nfi'):
    raise SystemExit("Unexpected end of boot installation")
installer = installer.replace("## KernelSU with SUSFS By Numbersf", "## Based on AnyKernel by Numbersf")
if "SUSFS" in installer or "module install" in installer:
    raise SystemExit("Unexpected module installer")
path.write_text(installer + "\n", encoding="utf-8", newline="\n")
PY_INSTALLER
grep -qx 'BLOCK=boot' AnyKernel3/anykernel.sh
grep -qx 'IS_SLOT_DEVICE=auto' AnyKernel3/anykernel.sh
grep -qx 'PATCH_VBMETA_FLAG=0' AnyKernel3/anykernel.sh
grep -qx 'do.devicecheck=1' AnyKernel3/anykernel.sh
grep -qx 'do.modules=0' AnyKernel3/anykernel.sh
if grep -Eq '^[[:space:]]*(patch_fstab|flash_generic|write_boot.*vendor)' AnyKernel3/anykernel.sh; then
  echo 'Unexpected installer operation' >&2
  exit 1
fi
for forbidden in \
  dtb dtb.img dtbo dtbo.img recovery_dtbo recovery_dtbo.img \
  vendor_boot vendor_boot.img init_boot init_boot.img vbmeta vbmeta.img \
  vendor_kernel_boot vendor_kernel_boot.img vendor_dlkm vendor_dlkm.img \
  system_dlkm system_dlkm.img recovery recovery.img abl abl.img \
  vendor_ramdisk vendor_patch modules; do
  test ! -e "AnyKernel3/$forbidden"
done
test -z "$(find AnyKernel3 -type f \( -iname '*.zip' -o -iname '*.apk' -o -iname '*.img' -o -iname '*.ko' \) -print -quit)"
k_number="${K_NUMBER:?GitHub workflow run number is required for the package label}"
cp inputs.lock.json artifacts/inputs.lock.json
cp AnyKernel3/anykernel.sh artifacts/packaged_anykernel.sh
(
  cd AnyKernel3
  zip -r9 "../artifacts/PLK110_A67_K${k_number}_KernelSU.zip" .
)
python3 - <<'PY'
import hashlib
import json
import os
from pathlib import Path
lock = json.loads(Path('inputs.lock.json').read_text())
record = {
    'K': int(os.environ['K_NUMBER']), 'definition_commit': os.environ['GITHUB_SHA'],
    'image_sha256': hashlib.sha256(Path('artifacts/Image').read_bytes()).hexdigest(),
    'kernelsu': lock['kernelsu'], 'susfs': lock['susfs'], 'anykernel': lock['anykernel'],
    'selinux': 'native A67 with upstream KernelSU access control',
    'per_app_path_or_state_hiding': False,
    'pguard': False, 'embedded_k_number': False,
    'on_device': 'UNTESTED; not installed or booted by CI',
}
Path('artifacts/BUILD_RECORD.json').write_text(json.dumps(record, indent=2) + '\n')
PY
cat > artifacts/READ_ME.txt <<'EOF'
Target: OnePlus 15 PLK110, PLK110_16.0.8.302(CN01), A67, stock scheduler.
Pinned tiann KernelSU with the LOAD_POLICY authorization check. See inputs.lock.json.
A67 uses its native SELinux and filesystem paths. The embedded IKCONFIG is the actual build configuration.
The AnyKernel package carries the verified Image for boot on the active slot.
The release and stock module ABI are checked against the A67 baseline.
Build verification is recorded in VERDICT.json and OFFICIAL_IMAGE_GATE.json.
EOF
