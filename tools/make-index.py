#!/usr/bin/env python3
"""Build opm-index.toml from a folder of packaged releases.

Layout:
    recipes/NAME/opm.toml                   one manifest per package
    dist/NAME-VERSION-OS-ARCH.tar.gz        one archive per platform

Usage:
    python3 tools/make-index.py OWNER/REPO [repository-name]

Upload each archive to a release tagged NAME-vVERSION, then commit the index.
Needs Python 3.11 or newer.
"""

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ARCHIVE = re.compile(
    r"^(?P<name>[a-z0-9_-]+?)-(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)"
    r"-(?P<os>android|linux)-(?P<arch>aarch64|arm64|x86_64)\.tar\.gz$"
)


def quote(text):
    return json.dumps(text, ensure_ascii=False)


def version_key(version):
    core, _, pre = version.partition("-")
    return tuple(int(part) for part in core.split(".")), pre == "", pre


FOLDERS = ("aarch64", "x86_64", "arm64", "dist")


def collect(root):
    packages = {}
    seen = set()
    for folder in FOLDERS:
        for path in sorted((root / folder).glob("*.tar.gz")):
            match = ARCHIVE.match(path.name)
            if not match:
                sys.exit(f"Unexpected archive name: {folder}/{path.name}")
            # arm64 is another name for aarch64.
            arch = "aarch64" if match["arch"] == "arm64" else match["arch"]
            key = (match["name"], match["version"], match["os"], arch)
            if key in seen:
                continue
            seen.add(key)
            versions = packages.setdefault(match["name"], {})
            versions.setdefault(match["version"], []).append((match["os"], arch, path))
    return packages


def dropped(index, packages, removed):
    """Entries in the current index that would vanish without being asked to."""
    if not index.is_file():
        return []
    missing = []
    for package in tomllib.loads(index.read_text()).get("packages", []):
        if package["name"] in removed:
            continue
        builds = packages.get(package["name"], {})
        for version in package.get("versions", []):
            here = {(os_name, arch) for os_name, arch, _ in builds.get(version["version"], [])}
            for artifact in version.get("artifacts", []):
                if (artifact["os"], artifact["arch"]) not in here:
                    missing.append(
                        f"{package['name']} {version['version']} {artifact['os']}-{artifact['arch']}"
                    )
    return missing


def upload(slug, root):
    """Create each NAME-vVERSION release if needed and attach its archives."""
    for name, versions in collect(root).items():
        for version, builds in versions.items():
            tag = f"{name}-v{version}"
            exists = subprocess.run(
                ["gh", "release", "view", tag, "--repo", slug], capture_output=True
            ).returncode == 0
            if not exists:
                subprocess.run(
                    ["gh", "release", "create", tag, "--repo", slug, "--title", tag, "--notes", tag],
                    check=True,
                )
            files = [str(path) for _, _, path in builds]
            subprocess.run(["gh", "release", "upload", tag, *files, "--repo", slug], check=True)


def build(slug, repo_name, root=Path(".")):
    packages = collect(root)
    if not packages:
        sys.exit("No archives found in aarch64/, x86_64/ or dist/")

    out = [
        "format_version = 1",
        "",
        "[repository]",
        f"name = {quote(repo_name)}",
        'provider = "github"',
        f'url = "https://github.com/{slug}"',
        "ttl_seconds = 3600",
    ]
    for name, versions in sorted(packages.items()):
        manifest_path = root / "recipes" / name / "opm.toml"
        if not manifest_path.is_file():
            sys.exit(f"Missing {manifest_path}")
        manifest = tomllib.loads(manifest_path.read_text())
        info = manifest["package"]

        out += ["", "[[packages]]", f"name = {quote(name)}"]
        for key in ("description", "license"):
            if key in info:
                out.append(f"{key} = {quote(info[key])}")

        # Newest first: `opm repo search` shows the first entry.
        for version in sorted(versions, key=version_key, reverse=True):
            out += ["", "[[packages.versions]]", f"version = {quote(version)}"]
            # Dependencies come from the current manifest, so only trust them for that version.
            deps = manifest.get("dependencies", {}).get("runtime", {})
            if deps and version == info["version"]:
                out += ["", "[packages.versions.runtime_dependencies]"]
                out += [f"{quote(dep)} = {quote(req)}" for dep, req in sorted(deps.items())]
            for os_name, arch, path in versions[version]:
                data = path.read_bytes()
                url = f"https://github.com/{slug}/releases/download/{name}-v{version}/{path.name}"
                out += [
                    "",
                    "[[packages.versions.artifacts]]",
                    f"os = {quote(os_name)}",
                    f"arch = {quote(arch)}",
                    f"filename = {quote(path.name)}",
                    f"url = {quote(url)}",
                    f'sha256 = "{hashlib.sha256(data).hexdigest()}"',
                    f"size = {len(data)}",
                ]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    args = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    if not args or args[0].count("/") != 1:
        sys.exit(__doc__)
    slug = args[0]
    name = args[1] if len(args) > 1 else slug.split("/")[1].lower()
    index = Path("opm-index.toml")
    marker = Path(".removed")
    removed = marker.read_text().split() if marker.is_file() else []
    lost = dropped(index, collect(Path(".")), removed)
    if lost and "--replace" not in sys.argv:
        sys.exit(
            "Not writing the index, because these entries would disappear:\n  "
            + "\n  ".join(lost)
            + "\nCopy their archives back, or add --replace to drop them."
        )
    index.write_text(build(slug, name))
    print("Wrote opm-index.toml")
    if "--upload" in sys.argv:
        upload(slug, Path("."))
        print("Uploaded. Now commit and push opm-index.toml.")
