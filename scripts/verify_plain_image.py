"""Check the scope of the A67 KernelSU-only Image and the linked #4000 permission callback."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct

from config_policy import config


KSU_COMMIT = '9041b5402c80bf9585a9daec89bccd8070370d80'
SET_SEPOLICY = 0xc0004b04
# kernel/supercall/supercall.h, AArch64 LP64 (unsigned, three pointers, bool).
IOCTL_ENTRY = struct.Struct('<I4xQQQB7x')
EXCLUDED = re.compile(
    r'susfs|selinux_hide|^ksu_handle_umount$|^ksu_kernel_umount_|^add_try_umount$|'
    r'^nuke_ext4_sysfs$|^backup_sepolicy$|^selnl_notify_policyload_filtered$|^plk110_pguard_|'
    r'^ksu_module_blacklist_init$|^ksu_supercall_cleanup_state$|^ksu_type_is_original$',
    re.IGNORECASE,
)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_policy_dispatch(image, symbols):
    base = symbols['_text']
    table = symbols['ksu_ioctl_handlers'] - base
    # The live dispatcher terminates at its first null handler. Do not accept
    # pointers assembled from unrelated strings, padding or a later array.
    end = min(address for address in symbols.values() if address > base + table) - base
    require(0 <= table < end <= len(image), 'invalid KSU ioctl table range')
    matches = 0
    terminated = False
    for offset in range(table, end - IOCTL_ENTRY.size + 1, IOCTL_ENTRY.size):
        cmd, name, handler, permission, allow_su_session = IOCTL_ENTRY.unpack_from(image, offset)
        if not handler:
            terminated = (cmd, name, permission, allow_su_session) == (0, 0, 0, 0)
            break
        if cmd == SET_SEPOLICY:
            matches += 1
            require(0 <= name - base < len(image) and image.startswith(b'SET_SEPOLICY\0', name - base),
                    'SET_SEPOLICY name mismatch')
            require(handler == symbols['do_set_sepolicy'], 'incorrect SET_SEPOLICY handler')
            require(permission == symbols['require_load_policy_perm'], 'incorrect SET_SEPOLICY permission callback')
            require(allow_su_session == 0, 'SET_SEPOLICY permits a su session override')
    require(terminated and matches == 1, 'incomplete or ambiguous SET_SEPOLICY dispatch')

    # A67 uses arm64 without LTO. A direct B/BL encodes a signed PC-relative
    # displacement in words. Confirm the linked callback reaches the stock AVC.
    start = symbols['require_load_policy_perm']
    end = min(address for address in symbols.values() if address > start)
    require(0 <= start - base < end - base <= len(image), 'invalid LOAD_POLICY callback range')
    for pc in range(start, end - 3, 4):
        word, = struct.unpack_from('<I', image, pc - base)
        if word >> 26 in (0b000101, 0b100101):
            imm26 = word & 0x03ffffff
            distance = imm26 - (1 << 26) if imm26 & (1 << 25) else imm26
            if pc + distance * 4 == symbols['avc_has_perm']:
                return
    raise ValueError('LOAD_POLICY callback has no direct branch to avc_has_perm')


def verify_artifacts(out, lock):
    verdict = json.loads((out / 'VERDICT.json').read_text())
    require(verdict['passed'] is True and verdict['exact_stock_banner_match'] is True,
            'A67 ABI, configuration, banner or signer verification failed')
    require(lock['kernelsu']['commit'] == KSU_COMMIT, 'unexpected KernelSU commit')
    files = {}
    for name, key in (('Image', 'image_sha256'), ('System.map', 'system_map_sha256'),
                      ('image.config', 'embedded_ikconfig_sha256'), ('Module.symvers', 'module_symvers_sha256')):
        files[name] = (out / name).read_bytes()
        require(hashlib.sha256(files[name]).hexdigest() == verdict[key], f'{name} differs from the ABI verdict')
    image = files['Image']
    require(image[56:60] == b'ARM\x64', 'invalid arm64 Image header')
    actual = config(files['image.config'].decode())
    for name in ('KSU', 'SECURITY_SELINUX', 'MODVERSIONS', 'SCHED_CLASS_EXT'):
        require(actual.get('CONFIG_' + name) == 'y', f'missing built-in CONFIG_{name}')
    extra = [name for name, value in actual.items() if name.startswith(('CONFIG_KSU_', 'CONFIG_SUSFS',
             'CONFIG_KPM', 'CONFIG_PLK110_PARTITION_GUARD')) and value != 'n']
    require(not extra, f'unexpected enabled configuration: {extra}')
    symbols = {}
    for addr, _, name in re.findall(r'^([A-Fa-f0-9]+) (\S) (\S+)\r?$', files['System.map'].decode(), re.M):
        symbols[name] = int(addr, 16)
    found = sorted(name for name in symbols if EXCLUDED.search(name))
    require(not found, f'excluded implementation in System.map: {found[:8]}')
    require({'kernelsu_init', 'ksu_install_fd', 'ksu_install_su_fd',
             'ksu_preinit_init', 'ksu_preinit_handle_execve'} <= symbols.keys(),
            'missing compiled KernelSU entry points')
    runner = symbols['ksu_preinit_runner_start'] - symbols['_text']
    runner_end = symbols['ksu_preinit_runner_end'] - symbols['_text']
    require(0 <= runner < runner_end <= len(image) and runner_end - runner >= 64
            and image[runner:runner + 6] == b'\x7fELF\x02\x01'
            and struct.unpack_from('<H', image, runner + 18)[0] == 183,
            'missing embedded AArch64 preinit executable')
    verify_policy_dispatch(image, symbols)
    for field in ('package', 'certificate_sha256'):
        require(lock['manager'][field].encode() in image, f'configured manager {field} missing from Image')
    return {'passed': True, 'image_sha256': verdict['image_sha256'], 'kernelsu': lock['kernelsu'],
            'load_policy_ioctl_callback': 'require_load_policy_perm', 'avc_call': 'avc_has_perm',
            'preinit_runner_bytes': runner_end - runner,
            'stock_module_abi': verdict['module_abi'], 'stock_module_signer': verdict['stock_signer_trust'],
            'device_boot_and_module_loading': 'UNTESTED'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, default=Path('artifacts'))
    parser.add_argument('--lock', type=Path, default=Path('inputs.lock.json'))
    args = parser.parse_args()
    gate = args.artifacts / 'OFFICIAL_IMAGE_GATE.json'
    gate.unlink(missing_ok=True)
    result = verify_artifacts(args.artifacts, json.loads(args.lock.read_text()))
    gate.write_text(json.dumps(result, indent=2) + '\n')
    print('PASS: linked #4000 permission gate, permitted image scope and stock ABI.')


if __name__ == '__main__':
    main()
