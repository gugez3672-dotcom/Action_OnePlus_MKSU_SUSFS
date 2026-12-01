"""Regressions for the K43 compiled permission gate and truthful embedded configuration."""
import gzip
import hashlib
import json
from pathlib import Path
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest

from verify_plain_image import IOCTL_ENTRY, KSU_COMMIT, SET_SEPOLICY, verify_artifacts


ROOT = Path(__file__).resolve().parents[1]
BASE = 0xffffffc080000000


class PlainImageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.manager = {'package': 'com.daily.notes', 'certificate_sha256': 'ab' * 32}
        self.lock = {'kernelsu': {'commit': KSU_COMMIT}, 'manager': self.manager}
        self.image = bytearray(0x1000)
        self.image[56:60] = b'ARM\x64'
        self.image[0x80:0x8d] = b'SET_SEPOLICY\0'
        self.image[0xb0:0xbe] = b'Linux version '
        self.image[0xbe:0xc3] = b'6.12\0'
        self.image[0x160:0x16f] = b'com.daily.notes'
        self.image[0x180:0x1c0] = self.manager['certificate_sha256'].encode()
        self.offsets = {
            '_text': 0, 'avc_has_perm': 0x50, 'do_set_sepolicy': 0x60, 'only_root': 0x70,
            'require_load_policy_perm': 0x100, 'kernelsu_init': 0x120, 'ksu_install_fd': 0x140,
            'ksu_install_su_fd': 0x148, 'ksu_ioctl_handlers': 0x200,
            'system_certificate_list_size': 0x300, 'system_certificate_list': 0x308,
            'ksu_preinit_init': 0x860, 'ksu_preinit_handle_execve': 0x870,
            'ksu_preinit_runner_start': 0x900, 'ksu_preinit_runner_end': 0x940,
        }
        self.image[0x900:0x906] = b'\x7fELF\x02\x01'
        struct.pack_into('<H', self.image, 0x900 + 18, 183)
        self.symbol_map = ''.join(f'{BASE + offset:016x} T {name}\n' for name, offset in self.offsets.items())
        (self.out / 'System.map').write_text(self.symbol_map)
        self.image[0x200:0x200 + IOCTL_ENTRY.size] = IOCTL_ENTRY.pack(
            SET_SEPOLICY, BASE + 0x80, BASE + 0x60, BASE + 0x100, 0)
        branch = 0x94000000 | (((0x50 - 0x100) // 4) & 0x03ffffff)
        struct.pack_into('<I', self.image, 0x100, branch)
        cert = ROOT / 'baselines/PLK110_A67_stock_module_signer.pem'
        der = ssl.PEM_cert_to_DER_cert(cert.read_text())
        struct.pack_into('<Q', self.image, 0x300, len(der))
        self.image[0x308:0x308 + len(der)] = der
        stock = ('CONFIG_CC_VERSION_TEXT="fixture"\nCONFIG_MODVERSIONS=y\n'
                 'CONFIG_SCHED_CLASS_EXT=y\nCONFIG_SECURITY_SELINUX=y\n')
        (self.out / 'stock').write_bytes(stock.encode())
        self.actual = (stock + 'CONFIG_KSU=y\nCONFIG_SYSTEM_TRUSTED_KEYS="certs/plk110_stock.pem"\n').encode()
        (self.out / 'gki_preflight.config').write_bytes(self.actual)
        (self.out / 'banner').write_text('Linux version 6.12\n')
        abi = {'config_sha256': hashlib.sha256(stock.encode()).hexdigest(), 'module_exports': ['external'],
               'required_symbol_crcs': {'internal': ['0x12345678'], 'external': ['0x31415926']},
               'modules': ['fixture.ko']}
        (self.out / 'abi').write_text(json.dumps(abi))
        (self.out / 'Module.symvers').write_text('0x12345678\tinternal\tvmlinux\tEXPORT_SYMBOL\n')

    def verify_abi(self, embedded=None):
        payload = gzip.compress(self.actual if embedded is None else embedded)
        (self.out / 'Image').write_bytes(self.image + b'IKCFG_ST' + payload + b'IKCFG_ED')
        proc = subprocess.run([sys.executable, str(ROOT / 'scripts/verify_gki.py'),
                               '--artifacts', str(self.out), '--baseline', str(self.out / 'stock'),
                               '--abi', str(self.out / 'abi'), '--release', '6.12',
                               '--banner', str(self.out / 'banner'), '--certificate',
                               str(ROOT / 'baselines/PLK110_A67_stock_module_signer.pem'),
                               '--additions', str(ROOT / 'baselines/PLK110_A67_plain.config.additions')],
                              capture_output=True, text=True)
        report = self.out / 'VERDICT.json'
        self.assertTrue(report.exists(), proc.stderr)
        self.assertEqual(json.loads(report.read_text())['passed'], proc.returncode == 0, proc.stderr)
        return proc.returncode

    def test_image_and_abi(self):
        self.assertEqual(self.verify_abi(), 0)
        report = verify_artifacts(self.out, self.lock)
        self.assertTrue(report['passed'])
        self.assertEqual(report['stock_module_abi']['resolved_by_existing_modules'], 1)
        self.assertEqual((self.out / 'image.config').read_bytes(), self.actual)

    def test_embedded_config_must_match(self):
        self.assertNotEqual(self.verify_abi(self.actual.replace(b'CONFIG_KSU=y\n', b'')), 0)
        report = json.loads((self.out / 'VERDICT.json').read_text())
        self.assertIn('CONFIG_KSU', report['preflight_vs_image_config_differences'])

    def test_wrong_crc_and_missing_signer(self):
        (self.out / 'Module.symvers').write_text('0xfedcba98\tinternal\tvmlinux\tEXPORT_SYMBOL\n')
        struct.pack_into('<Q', self.image, 0x300, 0)
        self.assertNotEqual(self.verify_abi(), 0)
        report = json.loads((self.out / 'VERDICT.json').read_text())
        self.assertIn('internal', report['module_abi']['crc_mismatches'])
        self.assertFalse(report['stock_signer_trust']['present_in_builtin_trust_table'])

    def test_old_callback_and_su_session_override(self):
        for callback, override, reason in ((0x70, 0, 'permission callback'), (0x100, 1, 'session override')):
            with self.subTest(reason=reason):
                IOCTL_ENTRY.pack_into(self.image, 0x200, SET_SEPOLICY,
                                      BASE + 0x80, BASE + 0x60, BASE + callback, override)
                self.assertEqual(self.verify_abi(), 0)
                with self.assertRaisesRegex(ValueError, reason):
                    verify_artifacts(self.out, self.lock)

    def test_callback_does_not_reach_avc(self):
        struct.pack_into('<I', self.image, 0x100, 0xd65f03c0)  # RET
        self.assertEqual(self.verify_abi(), 0)
        with self.assertRaisesRegex(ValueError, 'no direct branch'):
            verify_artifacts(self.out, self.lock)

    def test_excluded_and_mixed_artifacts(self):
        (self.out / 'System.map').write_text(self.symbol_map + f'{BASE + 0x400:016x} T ksu_handle_umount\n')
        self.assertEqual(self.verify_abi(), 0)
        with self.assertRaisesRegex(ValueError, 'excluded implementation'):
            verify_artifacts(self.out, self.lock)
        (self.out / 'System.map').write_text(self.symbol_map)
        with self.assertRaisesRegex(ValueError, 'differs from the ABI verdict'):
            verify_artifacts(self.out, self.lock)


if __name__ == '__main__':
    unittest.main()
