#!/usr/bin/env python3
"""Build dist/<name>-<version>.zip for upload to Aria Automation. Needs Python 3 with pip, and internet access.

Dependencies are fetched as Linux x86_64 / Python 3.10 wheels, so this runs on any OS."""
import hashlib
import pathlib
import shutil
import subprocess
import sys
import zipfile

NAME, VERSION = "InfobloxNIOS", "0.1.0"
ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"


def install(requirements, target):
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--no-compile", "--disable-pip-version-check",
                    "--target", str(target), "--platform", "manylinux2014_x86_64", "--platform", "manylinux_2_17_x86_64",
                    "--python-version", "3.10", "--implementation", "cp", "--abi", "cp310", "--abi", "abi3", "--abi", "none",
                    "--only-binary=:all:", "-r", str(requirements)], check=True)


def zip_dir(source, target):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(str(path.relative_to(source)), (2020, 1, 1, 0, 0, 0))  # same input, same zip
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            archive.writestr(info, path.read_bytes())


def fill(path):
    return path.read_text().replace("@provider.name@", NAME).replace("@provider.version@", VERSION)


def main():
    shutil.rmtree(BUILD, ignore_errors=True)
    bundle, package = BUILD / "bundle", BUILD / "package"
    bundle.mkdir(parents=True)
    package.mkdir()
    install(ROOT / "requirements/base.txt", BUILD / "deps")

    for action in sorted(p for p in (ROOT / "src/actions").iterdir() if p.is_dir()):
        stage = BUILD / "stage" / action.name
        shutil.copytree(BUILD / "deps", stage)
        extra = ROOT / "requirements" / f"{action.name}.txt"
        if extra.exists():
            install(extra, stage)
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / "src/common", stage, dirs_exist_ok=True, ignore=ignore)
        shutil.copy(action / "source.py", stage)
        shutil.rmtree(stage / "bin", ignore_errors=True)
        zip_dir(stage, bundle / f"{action.name}.zip")
        (bundle / f"{action.name}.abx").write_text(fill(ROOT / "package/abx" / f"{action.name}.abx"))

    zip_dir(bundle, package / "bundle.zip")
    digest = hashlib.sha256((package / "bundle.zip").read_bytes()).hexdigest()
    (package / "signature").write_text(f"{digest} *bundle.zip\n")
    (package / "registration.yaml").write_text(fill(ROOT / "package/registration.yaml"))
    for name in ("package/endpoint-schema.json", "package/logo.png", "CHANGELOG.md"):
        shutil.copy(ROOT / name, package)

    dist = ROOT / "dist" / f"{NAME}-{VERSION}.zip"
    dist.parent.mkdir(exist_ok=True)
    zip_dir(package, dist)
    print(f"Built {dist} ({dist.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
