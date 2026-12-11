# SPDX-License-Identifier: CPAL-1.0
# Quantum Leap. Original Developer: Blaine Bouvier, Copyright (c) 2026.
"""Exercise the native archive, staged lifecycle and Debian payload without root."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("package_qldns", ROOT / "tools/package_qldns.py")
packager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packager)


@unittest.skipUnless(os.name == "posix" and shutil.which("gcc") and platform.machine() in ("x86_64", "aarch64"),
                     "requires a supported Linux native C compiler for ELF fixtures")
class QldnsPackaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiled = tempfile.TemporaryDirectory(prefix="qldns-native-fixture-")
        cls.addClassCleanup(cls.compiled.cleanup)
        cls.compile_root = Path(cls.compiled.name)
        source = cls.compile_root / "fixture.c"
        source.write_text('#include <stdio.h>\nint main(void) { puts("native packaging fixture"); return 0; }\n')
        cls.static_binary = cls.compile_root / "static-fixture"
        cls.dynamic_binary = cls.compile_root / "dynamic-fixture"
        subprocess.run(["gcc", "-O2", "-s", str(source), "-o", str(cls.dynamic_binary)], check=True, capture_output=True)
        result = subprocess.run(["gcc", "-O2", "-s", "-static", str(source), "-o", str(cls.static_binary)], capture_output=True)
        cls.static_available = result.returncode == 0
        cls.arch = "x86_64" if platform.machine() == "x86_64" else "aarch64"
        cls.target = cls.arch + "-unknown-linux-musl"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="qldns-packaging-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.bundle = self.base / "bundle"
        shutil.copytree(ROOT / "packaging/qldns", self.bundle)
        (self.bundle / "bin").mkdir()
        binary = self.static_binary if self.static_available else self.dynamic_binary
        for name in packager.BINARIES:
            shutil.copy2(binary, self.bundle / "bin" / name)
        (self.bundle / "docs").mkdir()
        (self.bundle / "docs/QLDNS_INSTALL.md").write_text("Installation test fixture\n")
        for name in ("LICENSE", "ATTRIBUTION.md"):
            shutil.copy2(ROOT / name, self.bundle / name)
        self.stage = self.base / "stage with spaces"
        self.prefix = "/opt/qldns"
        self.config = "/etc/qldns-test"
        self.calls = self.base / "host-command-calls"
        self.forbidden = self.base / "forbidden"
        self.forbidden.mkdir()
        for name in ("systemctl", "rc-service", "rc-update", "useradd", "groupadd", "adduser", "addgroup", "chown", "chgrp"):
            path = self.forbidden / name
            path.write_text('#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "$QLDNS_HOST_CALLS"\nexit 99\n')
            path.chmod(0o755)
        self.environment = os.environ.copy()
        self.environment["PATH"] = str(self.forbidden) + os.pathsep + self.environment["PATH"]
        self.environment["QLDNS_HOST_CALLS"] = str(self.calls)

    def script(self, name, *extra, check=True):
        command = ["sh", str(self.bundle / name), "--prefix", self.prefix, "--sysconfdir", self.config,
                   "--destdir", str(self.stage), *extra]
        return subprocess.run(command, env=self.environment, check=check, text=True, capture_output=True, timeout=30)

    def staged(self, logical):
        return self.stage / logical.lstrip("/")

    def assert_no_host_calls(self):
        self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else "")

    def test_systemd_stage_executes_native_binaries_and_renders_final_paths(self):
        self.script("install.sh", "--init", "systemd")
        for name, action in (("client", "daemon"), ("server", "serve")):
            executable = self.staged(self.prefix + "/bin/qldns-" + name)
            result = subprocess.run([str(executable), "--help"], check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), "native packaging fixture")
            self.assertEqual(stat.S_IMODE(executable.stat().st_mode), 0o755)
            service = self.staged("/etc/systemd/system/qldns-" + name + ".service").read_text()
            self.assertIn("ExecStart=" + self.prefix + "/bin/qldns-" + name + " " + action + " --config " + self.config + "/" + name + ".json", service)
            self.assertIn("RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", service)
            self.assertNotIn(str(self.stage), service)
            self.assertNotIn("@PREFIX@", service)
            self.assertFalse(self.staged(self.config + "/" + name + ".json").exists())
        client = json.loads(self.staged(self.config + "/client.json.example").read_text())
        self.assertEqual(client["identity"], self.config + "/client.seed")
        self.assertEqual(client["socket"], "/run/qldns/client.sock")
        self.assertFalse(self.staged("/run/qldns").exists())
        self.assert_no_host_calls()

    def test_install_and_uninstall_preserve_operator_configuration_keys_and_modes(self):
        config = self.staged(self.config)
        config.mkdir(parents=True, mode=0o700)
        for name in ("server.json", "client.json", "server.seed", "client.seed", "resolver.pub", "zones.json"):
            (config / name).write_text("operator-owned " + name)
            (config / name).chmod(0o600)
        self.script("install.sh", "--init", "openrc")
        self.script("install.sh", "--init", "openrc")
        self.script("uninstall.sh")
        for name in ("server.json", "client.json", "server.seed", "client.seed", "resolver.pub", "zones.json"):
            self.assertEqual((config / name).read_text(), "operator-owned " + name)
            self.assertEqual(stat.S_IMODE((config / name).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o700)
        self.assertFalse(self.staged(self.prefix + "/bin/qldns-client").exists())
        self.assertFalse(self.staged("/etc/init.d/qldns-server").exists())
        self.assert_no_host_calls()

    def test_components_keep_separate_notices_during_independent_removal(self):
        self.script("install.sh", "--component", "client", "--init", "none")
        self.assertFalse(self.staged(self.prefix + "/bin/qldns-server").exists())
        self.script("install.sh", "--component", "server", "--init", "openrc")
        init = self.staged("/etc/init.d/qldns-server")
        self.assertTrue(init.stat().st_mode & stat.S_IXUSR)
        self.assertIn('command="' + self.prefix + '/bin/qldns-server"', init.read_text())
        self.script("uninstall.sh", "--component", "client")
        self.assertTrue(self.staged(self.prefix + "/bin/qldns-server").exists())
        self.assertTrue(self.staged(self.prefix + "/share/doc/qldns-server/LICENSE").exists())
        self.assertFalse(self.staged(self.prefix + "/share/doc/qldns-client/LICENSE").exists())
        self.script("uninstall.sh", "--component", "server")
        self.assertFalse(self.staged(self.prefix + "/share/doc/qldns-server/LICENSE").exists())
        self.script("uninstall.sh")  # A second removal is harmless.
        self.assert_no_host_calls()

    def test_staged_auto_init_has_no_active_service_and_init_switch_remains_managed(self):
        result = self.script("install.sh", "--component", "client")
        self.assertIn("init: none", result.stdout)
        self.assertFalse(self.staged("/etc/systemd").exists())
        self.script("install.sh", "--component", "client", "--init", "systemd")
        self.script("install.sh", "--component", "client", "--init", "openrc")
        self.script("uninstall.sh", "--component", "client")
        self.assertFalse(self.staged("/etc/systemd/system/qldns-client.service").exists())
        self.assertFalse(self.staged("/etc/init.d/qldns-client").exists())
        self.assert_no_host_calls()

    def test_modified_managed_service_is_preserved_by_upgrade_and_uninstall(self):
        self.script("install.sh", "--init", "systemd")
        service = self.staged("/etc/systemd/system/qldns-client.service")
        service.write_text(service.read_text() + "# operator override\n")
        modified = service.read_bytes()
        result = self.script("install.sh", "--init", "systemd", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to overwrite", result.stderr)
        result = self.script("uninstall.sh")
        self.assertIn("Preserving modified", result.stdout)
        self.assertEqual(service.read_bytes(), modified)
        self.assertFalse(self.staged(self.prefix + "/bin/qldns-client").exists())
        self.assert_no_host_calls()

    def test_stage_symlink_escape_and_traversal_are_rejected(self):
        outside = self.base / "outside"
        outside.mkdir()
        self.stage.mkdir()
        (self.stage / "opt").symlink_to(outside, target_is_directory=True)
        result = self.script("install.sh", "--init", "none", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])
        for bad in ("/opt/../outside", "/opt/x;touch", "/opt/x\npath"):
            with self.subTest(path=bad):
                result = self.script("install.sh", "--prefix", bad, check=False)
                self.assertNotEqual(result.returncode, 0)
        self.assert_no_host_calls()

    def test_malicious_receipt_fails_before_deleting_any_installed_file(self):
        self.script("install.sh", "--init", "none", "--component", "client")
        manifest = self.staged(self.prefix + "/share/qldns/manifests/client.list")
        manifest.write_text(manifest.read_text() + "0 0 /etc/unrelated\n")
        result = self.script("uninstall.sh", "--component", "client", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unmanaged path", result.stderr)
        self.assertTrue(self.staged(self.prefix + "/bin/qldns-client").exists())
        self.assert_no_host_calls()

    def package_fixture(self, component="server"):
        if not self.static_available:
            self.skipTest("native static libc development files are unavailable")
        root = self.base / ("source-" + component)
        shutil.copytree(ROOT / "packaging/qldns", root / "packaging/qldns")
        (root / "Cargo.toml").write_text('[package]\nname = "qldns-' + component + '"\nversion = "0.1.0"\n')
        (root / "docs").mkdir()
        (root / "docs/QLDNS_INSTALL.md").write_text("fixture install instructions\n")
        for name in ("LICENSE", "ATTRIBUTION.md"):
            shutil.copy2(ROOT / name, root / name)
        (root / "SOURCE.md").write_text("Source availability fixture\n")
        dependency = root / "DEPENDENCY-LICENSE"
        dependency.write_text("dependency notice fixture\n")
        notices = ([(dependency, "licenses/crates/fixture-1.0/LICENSE", 0o644)],
                   {"rust_toolchain": {"version": "rustc fixture"}})
        return root, notices

    def test_archive_has_native_payload_notices_exact_checksums_and_installs(self):
        root, notices = self.package_fixture()
        with mock.patch.object(packager, "collect_notices", return_value=notices):
            result = packager.build_package(root, self.bundle / "bin", self.base / "out", self.target, epoch=1234)
        artifact = Path(result["artifacts"][0])
        initial_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        with mock.patch.object(packager, "collect_notices", return_value=notices):
            packager.build_package(root, self.bundle / "bin", self.base / "out", self.target, epoch=1234)
        self.assertEqual(hashlib.sha256(artifact.read_bytes()).hexdigest(), initial_digest)
        self.assertEqual(artifact.with_name(artifact.name + ".sha256").read_text(), initial_digest + "  " + artifact.name + "\n")
        unpacked = self.base / "unpacked"
        with tarfile.open(artifact) as archive:
            top = "qldns-server-0.1.0-" + self.target
            names = archive.getnames()
            self.assertIn(top + "/LICENSE", names)
            self.assertIn(top + "/ATTRIBUTION.md", names)
            self.assertIn(top + "/SOURCE.md", names)
            self.assertNotIn(top + "/bin/qldns-client", names)
            self.assertIn(top + "/licenses/crates/fixture-1.0/LICENSE", names)
            self.assertFalse(any(name.endswith(".py") for name in names))
            self.assertTrue(all(member.uid == 0 and member.gid == 0 and member.mtime == 1234 for member in archive.getmembers()))
            # The optional filter is absent from older Python 3.9 patch releases.
            if hasattr(tarfile, "data_filter"):
                archive.extractall(unpacked, filter="data")
            else:
                archive.extractall(unpacked)
        self.bundle = unpacked / top
        for line in (self.bundle / "SHA256SUMS").read_text().splitlines():
            digest, relative = line.split("  ", 1)
            self.assertEqual(hashlib.sha256((self.bundle / relative).read_bytes()).hexdigest(), digest)
        self.script("install.sh", "--init", "none")
        installed = self.staged(self.prefix + "/share/doc/qldns-server/licenses/crates/fixture-1.0/LICENSE")
        self.assertEqual(installed.read_text(), "dependency notice fixture\n")
        self.script("uninstall.sh")
        self.assertFalse(installed.exists())

    def test_native_check_rejects_launchers_wrong_architecture_and_dynamic_musl(self):
        launcher = self.base / "launcher"
        launcher.write_text("#!/usr/bin/python3\nprint('not native')\n")
        with self.assertRaisesRegex(packager.PackagingError, "ELF"):
            packager.inspect_elf(launcher, self.target)
        wrong = "aarch64" if self.arch == "x86_64" else "x86_64"
        with self.assertRaisesRegex(packager.PackagingError, "valid executable"):
            packager.inspect_elf(self.dynamic_binary, wrong + "-unknown-linux-gnu")
        with self.assertRaisesRegex(packager.PackagingError, "require static"):
            packager.inspect_elf(self.dynamic_binary, self.target)
        info = packager.inspect_elf(self.dynamic_binary, self.arch + "-unknown-linux-gnu")
        self.assertFalse(info["static"])

    def test_standalone_archives_coinstall_and_default_to_their_own_component(self):
        binary_dir = self.bundle / "bin"
        bundles = {}
        deb_paths = []
        for component in ("server", "client"):
            root, notices = self.package_fixture(component)
            with mock.patch.object(packager, "collect_notices", return_value=notices):
                result = packager.build_package(root, binary_dir, self.base / "out", self.target,
                                                deb=bool(shutil.which("dpkg-deb")))
            self.assertEqual(result["component"], component)
            archive = Path(result["artifacts"][0])
            with tarfile.open(archive) as packaged:
                if hasattr(tarfile, "data_filter"):
                    packaged.extractall(self.base / "unpacked", filter="data")
                else:
                    packaged.extractall(self.base / "unpacked")
            bundle = self.base / "unpacked" / ("qldns-" + component + "-0.1.0-" + self.target)
            self.assertEqual((bundle / "COMPONENT").read_text().strip(), component)
            bundles[component] = bundle
            if len(result["artifacts"]) > 1:
                deb_paths.append(Path(result["artifacts"][1]))
            self.bundle = bundle
            self.script("install.sh", "--init", "systemd")
            other = "client" if component == "server" else "server"
            result = self.script("install.sh", "--component", other, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("contains only", result.stderr)
        self.bundle = bundles["server"]
        self.script("uninstall.sh")
        self.assertFalse(self.staged(self.prefix + "/bin/qldns-server").exists())
        self.assertTrue(self.staged(self.prefix + "/bin/qldns-client").exists())
        self.assertTrue(self.staged(self.prefix + "/share/doc/qldns-client/SOURCE.md").exists())
        self.bundle = bundles["client"]
        self.script("uninstall.sh")
        self.assertFalse(self.staged(self.prefix + "/bin/qldns-client").exists())
        if deb_paths:
            payload_files = []
            for index, deb in enumerate(deb_paths):
                payload = self.base / ("deb-coinstall-" + str(index))
                subprocess.run(["dpkg-deb", "--extract", str(deb), str(payload)], check=True, capture_output=True)
                payload_files.append({path.relative_to(payload).as_posix() for path in payload.rglob("*") if path.is_file()})
            self.assertEqual(payload_files[0] & payload_files[1], set())
        self.assert_no_host_calls()

    @unittest.skipUnless(shutil.which("dpkg-deb"), "requires dpkg-deb")
    def test_deb_payload_has_native_programs_and_no_automatic_service_start(self):
        root, notices = self.package_fixture("client")
        with mock.patch.object(packager, "collect_notices", return_value=notices):
            result = packager.build_package(root, self.bundle / "bin", self.base / "out", self.target, deb=True)
        deb = Path(result["artifacts"][1])
        payload = self.base / "deb-extract"
        control = self.base / "deb-control"
        subprocess.run(["dpkg-deb", "--extract", str(deb), str(payload)], check=True, capture_output=True)
        subprocess.run(["dpkg-deb", "--control", str(deb), str(control)], check=True, capture_output=True)
        for name in ("qldns-client",):
            executable = payload / "usr/bin" / name
            subprocess.run([str(executable), "--help"], check=True, capture_output=True)
            service = (payload / "usr/lib/systemd/system" / (name + ".service")).read_text()
            self.assertIn("ExecStart=/usr/bin/" + name, service)
        self.assertFalse((payload / "etc/qldns/client.json").exists())
        self.assertTrue((payload / "usr/share/doc/qldns-client/examples/client.json.example").exists())
        self.assertTrue((payload / "usr/share/doc/qldns-client/SOURCE.md").exists())
        self.assertFalse((payload / "usr/bin/qldns-server").exists())
        self.assertIn("Package: qldns-client", (control / "control").read_text())
        self.assertNotIn("python", (control / "control").read_text().lower())
        postinst = (control / "postinst").read_text()
        for command in ("systemctl", "invoke-rc.d", "deb-systemd-invoke", "rc-service"):
            self.assertNotIn(command, postinst)
        self.assert_no_host_calls()


if __name__ == "__main__":
    unittest.main()
