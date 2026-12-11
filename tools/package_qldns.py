#!/usr/bin/env python3
# SPDX-License-Identifier: CPAL-1.0
# Quantum Leap. Original Developer: Blaine Bouvier, Copyright (c) 2026.
"""Package native QLdns; infer a standalone component from the local Cargo package."""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile


TARGETS = {
    "x86_64-unknown-linux-gnu": (62, "amd64"),
    "x86_64-unknown-linux-musl": (62, "amd64"),
    "aarch64-unknown-linux-gnu": (183, "arm64"),
    "aarch64-unknown-linux-musl": (183, "arm64"),
}
BINARIES = ("qldns-client", "qldns-server")
NOTICE_PREFIXES = ("LICENSE", "COPYING", "NOTICE", "COPYRIGHT", "LICENCE", "ATTRIBUTION")


class PackagingError(RuntimeError):
    """The package cannot safely be assembled from these inputs."""


def run(args, cwd=None, *, env=None):
    try:
        return subprocess.run(args, cwd=cwd, env=env, check=True, text=True,
                              capture_output=True, timeout=120).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise PackagingError("command failed: {}: {}".format(args[0], detail.strip())) from exc


def safe_file(path, base):
    path, base = Path(path), Path(base)
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(base.resolve(strict=True))
        if path.is_symlink() or not stat.S_ISREG(resolved.stat().st_mode):
            raise ValueError("not a regular non-symlink file")
    except (OSError, ValueError) as exc:
        raise PackagingError("missing, non-regular or escaping input: {}".format(path)) from exc
    return resolved


def cargo_package(root):
    # Keep this build-only helper usable on distribution Python 3.9 and 3.10.
    # The package version is an explicit string in this repository's manifest.
    text = (root / "Cargo.toml").read_text(encoding="utf-8")
    package = re.search(r"(?ms)^\[package\]\s*\n(.*?)(?=^\[|\Z)", text)
    section = package.group(1) if package else ""
    version = re.search(r'^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"\s*(?:#.*)?$', section, re.MULTILINE)
    name = re.search(r'^name\s*=\s*"([A-Za-z0-9_-]+)"\s*(?:#.*)?$', section, re.MULTILINE)
    if not version or not name:
        raise PackagingError("Cargo.toml must contain an explicit package name and stable version")
    return name.group(1), version.group(1)


def version_from_manifest(root):
    name, version = cargo_package(root)
    if name in BINARIES:
        return version
    raise PackagingError("expected a standalone qldns-server or qldns-client Cargo package")


def inspect_elf(path, target):
    """Check architecture and whether a promised static musl build is self-contained.

    Reading ELF program headers avoids executing cross-compiled or untrusted
    release inputs. It also rejects shell/Python launcher scripts masquerading
    as native binaries. This is structural validation, not provenance proof.
    """
    if target not in TARGETS:
        raise PackagingError("unsupported package target: " + target)
    data = path.read_bytes()
    if len(data) < 64 or data[:7] != b"\x7fELF\x02\x01\x01":
        raise PackagingError("{} is not a little-endian 64-bit ELF executable".format(path.name))
    elf_type, machine = struct.unpack_from("<HH", data, 16)
    entry, phoff = struct.unpack_from("<QQ", data, 24)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    if (machine != TARGETS[target][0] or elf_type not in (2, 3) or not entry
            or phentsize != 56 or not phnum or phnum == 65535
            or phoff + phnum * phentsize > len(data)):
        raise PackagingError("{} is not a valid executable for {}".format(path.name, target))
    interpreter, needed, loaded = None, False, False
    for index in range(phnum):
        kind, _, offset, _, _, size, _, _ = struct.unpack_from("<IIQQQQQQ", data, phoff + index * phentsize)
        if offset + size > len(data):
            raise PackagingError("ELF segment exceeds input: " + path.name)
        if kind == 1:
            loaded = True
        elif kind == 3:
            interpreter = data[offset:offset + size].rstrip(b"\0").decode("ascii")
        elif kind == 2:
            if size % 16:
                raise PackagingError("invalid dynamic ELF segment: " + path.name)
            for position in range(offset, offset + size, 16):
                tag, _ = struct.unpack_from("<qQ", data, position)
                if tag == 0:
                    break
                if tag == 1:
                    needed = True
    if not loaded:
        raise PackagingError("ELF has no loadable segment: " + path.name)
    static_binary = interpreter is None and not needed
    if target.endswith("-musl") and not static_binary:
        raise PackagingError("musl portable packages require static binaries without a loader or DT_NEEDED")
    return {"elf_machine": machine, "interpreter": interpreter,
            "static": static_binary, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def collect_notices(root, target):
    metadata = json.loads(run(["cargo", "metadata", "--locked", "--offline", "--format-version", "1",
                               "--filter-platform", target], root))
    nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    root_id = metadata["resolve"]["root"]
    pending, closure = [root_id], set()
    while pending:
        package_id = pending.pop()
        if package_id not in closure:
            closure.add(package_id)
            pending.extend(dep["pkg"] for dep in nodes[package_id]["deps"])
    assets, packages = [], []
    for package in sorted(metadata["packages"], key=lambda p: (p["name"], p["version"])):
        if package["id"] not in closure or package["id"] == root_id:
            continue
        name, version, source = package["name"], package["version"], package["source"]
        if (not re.fullmatch(r"[A-Za-z0-9_.+-]+", name)
                or not re.fullmatch(r"[A-Za-z0-9_.+-]+", version)
                or (source is not None and
                    (not isinstance(source, str) or not source.startswith(("registry+", "git+"))))):
            raise PackagingError("unsupported dependency identity or source")
        package_root = Path(package["manifest_path"]).parent
        notices = {p for p in package_root.iterdir()
                   if p.name.upper().startswith(NOTICE_PREFIXES) and p.is_file()}
        if package.get("license_file"):
            notices.add(package_root / package["license_file"])
        if not notices:
            raise PackagingError("no dependency notices found for {} {}".format(name, version))
        names = []
        for notice in sorted(notices):
            checked = safe_file(notice, package_root)
            relative = notice.relative_to(package_root).as_posix()
            destination = "licenses/crates/{}-{}/{}".format(name, version, relative)
            names.append(destination)
            assets.append((checked, destination, 0o644))
        packages.append({"name": name, "version": version, "license": package.get("license"),
                         "source": source, "notice_files": names})
    rust_version = run(["rustc", "--version"], root)
    sysroot = Path(run(["rustc", "--print", "sysroot"], root))
    docs = sysroot / "share" / "doc" / "rust"
    notices = sorted(path for path in (docs / "licenses").rglob("*") if path.is_file())
    if not notices:
        raise PackagingError("Rust toolchain notices missing; use an official Rust toolchain with license files")
    if (docs / "COPYRIGHT-library.html").is_file():
        notices.append(docs / "COPYRIGHT-library.html")
    rust_names = []
    for notice in notices:
        relative = "licenses/rust/" + notice.relative_to(docs).as_posix()
        rust_names.append(relative)
        assets.append((safe_file(notice, docs), relative, 0o644))
    report = {"target": target, "scope": "Locked Cargo dependency closure including build dependencies; not every crate is necessarily linked.",
              "packages": packages, "rust_toolchain": {"version": rust_version, "notice_files": rust_names}}
    return assets, report


def json_bytes(data):
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")


def put(root, relative, data, mode=0o644):
    if (not re.fullmatch(r"[A-Za-z0-9_./+\-]+", relative)
            or relative.startswith("/") or ".." in Path(relative).parts):
        raise PackagingError("unsafe package path: " + relative)
    destination = root / relative
    if destination.exists():
        raise PackagingError("duplicate package path: " + relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    destination.chmod(mode)


def assemble(root, binary_dir, destination, target):
    package_name, core_version = cargo_package(root)
    if package_name in BINARIES:
        component, binaries = package_name.removeprefix("qldns-"), (package_name,)
    else:
        raise PackagingError("expected a qldns-server or qldns-client Cargo package")
    version = version_from_manifest(root)
    binary_info = {}
    for name in binaries:
        binary = safe_file(binary_dir / name, binary_dir)
        binary_info[name] = inspect_elf(binary, target)
        put(destination, "bin/" + name, binary.read_bytes(), 0o755)
    package_root = root / "packaging" / "qldns"
    for name in ("install.sh", "uninstall.sh", "common.sh"):
        put(destination, name, safe_file(package_root / name, package_root).read_bytes(), 0o755)
    put(destination, "COMPONENT", (component + "\n").encode("ascii"))
    for name in binaries:
        selected = name.removeprefix("qldns-")
        for relative in ("systemd/" + name + ".service.in", "openrc/" + name + ".in",
                         "config/" + selected + ".json.example"):
            put(destination, relative, safe_file(package_root / relative, package_root).read_bytes())
        if selected == "server":
            relative = "config/zones.json.example"
            put(destination, relative, safe_file(package_root / relative, package_root).read_bytes())
    for name in ("LICENSE", "ATTRIBUTION.md", "SOURCE.md", "docs/QLDNS_INSTALL.md"):
        put(destination, name, safe_file(root / name, root).read_bytes())
    if (root / "docs/QLDNS.md").is_file():
        put(destination, "docs/QLDNS.md", safe_file(root / "docs/QLDNS.md", root).read_bytes())
    notice_assets, report = collect_notices(root, target)
    for source, relative, mode in notice_assets:
        put(destination, relative, source.read_bytes(), mode)
    put(destination, "THIRD_PARTY.json", json_bytes(report))
    try:
        revision = run(["git", "rev-parse", "HEAD"], root)
        dirty = bool(run(["git", "status", "--porcelain"], root))
    except PackagingError:
        revision, dirty = None, None
    quantum_leap_version = next(
        (package["version"] for package in report.get("packages", []) if package["name"] == "quantum-leap"), None)
    info = {"package": package_name, "component": component, "version": version,
            "quantum_leap_version": quantum_leap_version,
            "target": target, "source_commit": revision, "source_dirty": dirty,
            "rust_version": report["rust_toolchain"]["version"], "binaries": binary_info,
            "runtime": "native Rust; no Python interpreter required",
            "protocol": "QLDNS/1 over QLS6 suite 2"}
    put(destination, "BUILD_INFO.json", json_bytes(info))
    sums = []
    for source in sorted(path for path in destination.rglob("*") if path.is_file()):
        sums.append("{}  {}\n".format(hashlib.sha256(source.read_bytes()).hexdigest(),
                                     source.relative_to(destination).as_posix()))
    put(destination, "SHA256SUMS", "".join(sums).encode("ascii"))
    return info


def write_tar(tree, output, top, epoch):
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".qldns-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=epoch) as compressed:
                with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                    for source in sorted(path for path in tree.rglob("*") if path.is_file()):
                        data = source.read_bytes()
                        member = tarfile.TarInfo(top + "/" + source.relative_to(tree).as_posix())
                        member.size, member.mode, member.mtime = len(data), stat.S_IMODE(source.stat().st_mode), epoch
                        archive.addfile(member, io.BytesIO(data))
            stream.flush()
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)


def write_deb(root, tree, output, info, epoch):
    # A .deb is intentionally built from the same checked static payload. GNU
    # builds need distro-specific shared-library dependency calculation instead
    # of a guessed minimum libc6 version, so this generic builder rejects them.
    if not all(record["static"] for record in info["binaries"].values()):
        raise PackagingError("--deb requires static binaries; build the musl target first")
    if not shutil.which("dpkg-deb"):
        raise PackagingError("--deb requires dpkg-deb (Debian package dpkg)")
    arch = TARGETS[info["target"]][1]
    package = info["package"]
    binaries = tuple(info["binaries"])
    docdir = "usr/share/doc/" + package
    with tempfile.TemporaryDirectory(prefix="qldns-deb-") as temporary:
        stage = Path(temporary) / "package"
        stage.mkdir()
        for name in binaries:
            put(stage, "usr/bin/" + name, (tree / "bin" / name).read_bytes(), 0o755)
            for init_dir, source_name, output_name, mode in (
                ("systemd", name + ".service.in", "usr/lib/systemd/system/" + name + ".service", 0o644),
                ("openrc", name + ".in", "usr/share/qldns/openrc/" + name, 0o755),
            ):
                rendered = (tree / init_dir / source_name).read_text().replace("@PREFIX@", "/usr").replace("@SYSCONFDIR@", "/etc/qldns")
                put(stage, output_name, rendered.encode(), mode)
        for source in sorted(path for path in tree.rglob("*") if path.is_file()):
            relative = source.relative_to(tree).as_posix()
            if relative.startswith("licenses/") or relative in ("LICENSE", "ATTRIBUTION.md", "SOURCE.md", "BUILD_INFO.json", "THIRD_PARTY.json"):
                put(stage, docdir + "/" + relative, source.read_bytes())
            elif relative.startswith("docs/"):
                put(stage, docdir + "/" + source.name, source.read_bytes())
            elif relative.startswith("config/"):
                example = source.read_text().replace("@SYSCONFDIR@", "/etc/qldns")
                put(stage, docdir + "/examples/" + source.name, example.encode())
        size = sum(path.stat().st_size for path in stage.rglob("*") if path.is_file())
        control = (
            "Package: {}\nVersion: {}-1\nSection: net\nPriority: optional\nArchitecture: {}\n"
            "Maintainer: Quantum Leap local build <root@localhost>\n"
            "Installed-Size: {}\nDepends: adduser\n"
            "Description: Native Quantum Leap name resolution server and client\n"
            " QLDNS/1 authoritative resolution and a local caching Unix socket daemon.\n"
            " Resolver sessions use QLS6 suite 2 and a pinned resolver public key.\n"
            " Services require explicit configuration and are not started automatically.\n"
        ).format(package, info["version"], arch, (size + 1023) // 1024)
        put(stage, "DEBIAN/control", control.encode())
        put(stage, "DEBIAN/postinst", (root / "packaging/qldns/debian/postinst").read_bytes(), 0o755)
        md5sums = "".join("{}  {}\n".format(hashlib.md5(path.read_bytes()).hexdigest(), path.relative_to(stage).as_posix())
                          for path in sorted(stage.rglob("*")) if path.is_file() and "DEBIAN" not in path.relative_to(stage).parts)
        put(stage, "DEBIAN/md5sums", md5sums.encode())
        environment = os.environ.copy()
        environment["SOURCE_DATE_EPOCH"] = str(epoch)
        run(["dpkg-deb", "--root-owner-group", "--build", str(stage), str(output)], env=environment)


def build_package(root, binary_dir, output_dir, target, *, deb=False, epoch=None):
    root, binary_dir, output_dir = Path(root), Path(binary_dir), Path(output_dir)
    if target not in TARGETS:
        raise PackagingError("unsupported package target: " + target)
    if epoch is None:
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    if epoch < 0 or epoch > 0xFFFFFFFF:
        raise PackagingError("SOURCE_DATE_EPOCH must fit a nonnegative gzip timestamp")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="qldns-package-") as temporary:
        tree = Path(temporary)
        info = assemble(root, binary_dir, tree, target)
        if deb and not all(record["static"] for record in info["binaries"].values()):
            raise PackagingError("--deb requires static binaries; build the musl target first")
        top = "{}-{}-{}".format(info["package"], info["version"], target)
        archive = output_dir / (top + ".tar.gz")
        write_tar(tree, archive, top, epoch)
        outputs = [archive]
        if deb:
            deb_path = output_dir / "{}_{}-1_{}.deb".format(info["package"], info["version"], TARGETS[target][1])
            write_deb(root, tree, deb_path, info, epoch)
            outputs.append(deb_path)
        for output in outputs:
            output.with_name(output.name + ".sha256").write_text(
                "{}  {}\n".format(hashlib.sha256(output.read_bytes()).hexdigest(), output.name), encoding="ascii")
        return {"package": info["package"], "component": info["component"],
                "version": info["version"], "target": target, "source_commit": info["source_commit"],
                "source_dirty": info["source_dirty"], "artifacts": [str(path.resolve()) for path in outputs]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary-dir", type=Path, required=True, help="directory containing this Cargo package's native binary")
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("dist/qldns"))
    parser.add_argument("--deb", action="store_true", help="also build a static-binary Debian package with dpkg-deb")
    args = parser.parse_args()
    try:
        result = build_package(Path(__file__).resolve().parents[1], args.binary_dir,
                               args.output_dir, args.target, deb=args.deb)
    except (PackagingError, OSError, ValueError, KeyError, TypeError, struct.error) as exc:
        parser.exit(1, "qldns packaging failed: {}\n".format(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
