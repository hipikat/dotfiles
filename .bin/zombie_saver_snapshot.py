"""Freeze and recover one macOS Project Zomboid installation and single-player world."""

import argparse
import ctypes
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

APP_ID = "108600"
MAC_STEAM = Path.home() / "Library/Application Support/Steam"
LAUNCHER = Path("Project Zomboid.app/Contents/MacOS/JavaAppLauncher")
PROFILE_PATHS = (
    "mods",
    "Workshop",
    "Lua",
    "modStorage",
    "Sandbox Presets",
    "options.ini",
    "key.ini",
    "joypads",
)
LOCK = "snapshot.lock.json"
LOCK_SUM = "snapshot.lock.sha256"
INDEX = "files.jsonl"
RECOVERY_HELPER = "recover.py"
FINDER_METADATA = ".DS_Store"
PLAY = """#!/bin/sh
set -eu
base=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
cd "$base/game"
exec "./Project Zomboid.app/Contents/MacOS/JavaAppLauncher" -nosteam "-cachedir=$base/profile" -modfolders mods
"""


def steam_manifest(path, section):
    """Read Steam's quoted KeyValues metadata without carrying account data into the lock."""
    tokens = iter(
        re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', path.read_text(encoding="utf-8-sig"))
    )

    def fields():
        result = {}
        for key, brace in tokens:
            if brace == "}":
                return result
            value, brace = next(tokens)
            result[key] = fields() if brace == "{" else value
        raise ValueError("missing closing brace")

    try:
        if next(tokens) != (section, "") or next(tokens) != ("", "{"):
            raise ValueError("unexpected section")
        return fields()
    except (StopIteration, ValueError) as exc:
        raise ValueError(f"Invalid Steam manifest {path.name}: {exc}") from exc


def entries(node, name="", boundary=None):
    """Walk either a real directory or the virtual parents that join capture sources."""
    if isinstance(node, dict):
        if name:
            yield name, None, None
        children = node.items()
    else:
        if boundary is None:
            boundary = node.resolve(strict=True)
        try:
            info = node.lstat()
        except FileNotFoundError:
            if node.name == FINDER_METADATA:
                return
            raise
        if node.name == FINDER_METADATA and stat.S_ISREG(info.st_mode):
            return
        if name:
            if stat.S_ISLNK(info.st_mode):
                target = Path(os.readlink(node))
                if target.is_absolute() or not node.resolve(strict=True).is_relative_to(
                    boundary
                ):
                    raise ValueError(f"Link goes outside the snapshot source: {name}")
            elif not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ValueError(f"Unsupported file type: {name}")
            yield name, node, info
        if not stat.S_ISDIR(info.st_mode):
            return
        children = ((p.name, p) for p in node.iterdir())
    for part, child in sorted(children):
        child_boundary = boundary
        if child_boundary is None and isinstance(child, Path):
            if child.is_symlink():
                raise ValueError(f"Expected a real snapshot source: {child}")
            child_boundary = child.resolve(strict=True)
        yield from entries(child, f"{name}/{part}" if name else part, child_boundary)


def layout(roots):
    tree = {}
    for relative, path in roots.items():
        parent = tree
        parts = Path(relative).parts
        for part in parts[:-1]:
            parent = parent.setdefault(part, {})
        parent[parts[-1]] = path
    return tree


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def json_line(value):
    return (json.dumps(value, separators=(",", ":")) + "\n").encode("ascii")


def inventory(tree):
    for name, path, info in entries(tree):
        if info is None or stat.S_ISDIR(info.st_mode):
            yield json_line([name, "dir"])
        elif stat.S_ISLNK(info.st_mode):
            yield json_line([name, "link", os.readlink(path)])
        else:
            record = [
                name,
                "file",
                stat.S_IMODE(info.st_mode),
                info.st_size,
                file_hash(path),
            ]
            resource_fork = path / "..namedfork/rsrc"
            if resource_fork.is_file():
                record.append(file_hash(resource_fork))
            yield json_line(record)


def source_state(tree):
    """Catch Steam updates, save rotations and profile edits during a capture."""
    digest = hashlib.sha256()
    total = 0
    for name, _, info in entries(tree):
        if info is not None:
            identity = [name, info.st_dev, info.st_ino, info.st_mode]
            # Creating a Finder file changes its parent. We already check each child.
            if not stat.S_ISDIR(info.st_mode):
                identity.extend((info.st_size, info.st_mtime_ns, info.st_ctime_ns))
            digest.update(json_line(identity))
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return digest.digest(), total


def saved_order(save, local_mods):
    # A world without its own mod selection uses the profile's default preset.
    preset = save / "mods.txt"
    source = "save"
    if not preset.is_file():
        preset = local_mods / "default.txt"
        source = "profile default" if preset.is_file() else "none"
    text = preset.read_text(encoding="utf-8-sig") if preset.is_file() else ""

    def values(key):
        return [
            v.strip() for v in re.findall(rf"(?m)^\s*{key}\s*=\s*([^,\r\n]+)", text)
        ]

    return source, [v.lstrip("\\") for v in values("mod")], values("map")


def mod_folders(parent, pattern):
    return sorted(p for p in parent.glob(pattern) if p.is_dir())


def mod_sources(workshop, profile):
    """Keep complete mod directories, including common and version-specific files."""
    local = mod_folders(profile / "mods", "*")
    packaged = mod_folders(workshop, "*/mods/*")
    staged = mod_folders(profile / "Workshop", "*/Contents/mods/*")
    return local, packaged + staged


def mod_coverage(workshop, profile, enabled):
    """Map save IDs to portable paths, so a reviewer can find their exact payloads."""
    local, packaged = mod_sources(workshop, profile)
    names = {p.name.casefold() for p in (profile / "mods").glob("*")}
    providers = {}
    problems = []
    for folder in packaged:
        if folder.name.casefold() in names:
            problems.append(f"Multiple local mod folders would be named {folder.name}")
        names.add(folder.name.casefold())
    for folder in local + packaged:
        if folder.is_relative_to(workshop):
            relative = Path("workshop") / folder.relative_to(workshop)
        else:
            relative = Path("profile") / folder.relative_to(profile)
        for info in [folder / "mod.info", *sorted(folder.glob("*/mod.info"))]:
            if info.is_file():
                for mod_id in re.findall(
                    r"(?im)^\s*id\s*=\s*([^\r\n]+)",
                    info.read_text(encoding="utf-8-sig", errors="replace"),
                ):
                    providers.setdefault(mod_id.strip(), set()).add(relative.as_posix())
    selected = {mod_id: sorted(providers.get(mod_id, ())) for mod_id in enabled}
    for mod_id, matches in selected.items():
        if not matches:
            problems.append(f"No installed provider for enabled mod {mod_id}")
        elif len(matches) > 1:
            problems.append(f"Multiple installed providers for enabled mod {mod_id}")
    return selected, problems


def saves_directory():
    return Path(
        os.environ.get("ZOMBOID_SAVES_DIR", Path.home() / "Zomboid/Saves")
    ).resolve()


def steamapps_directory():
    default = MAC_STEAM / "steamapps"
    return Path(os.environ.get("ZOMBOID_STEAMAPPS_DIR", default)).expanduser().resolve()


def backup_directory():
    return Path(
        os.environ.get("ZOMBOID_BACKUP_DIR", Path.home() / "Zomboid/Backups")
    ).resolve()


def capture_inputs(steam):
    saves = saves_directory()
    profile = saves.parent
    current = profile / "current"
    if not current.is_symlink():
        raise ValueError("Select a world with zombie-saver set-current first")
    world = current.resolve(strict=True).relative_to(saves)
    if len(world.parts) != 2:
        raise ValueError("Current save must have the form Saves/MODE/WORLD")
    backups = backup_directory()
    save = backups / world.name
    if not (save / "map_ver.bin").is_file():
        raise ValueError(
            "No completed backup for the current world. Save and quit, then run zombie-saver backup."
        )
    app = steam_manifest(steam / f"appmanifest_{APP_ID}.acf", "AppState")
    if (
        app["appid"] != APP_ID
        or app["StateFlags"] != "4"
        or not app["buildid"].isdigit()
    ):
        raise ValueError(
            "Steam must report a fully installed, idle Project Zomboid build"
        )
    install = app["installdir"]
    if Path(install).name != install or install in ("", ".", ".."):
        raise ValueError("Invalid Steam install directory")
    game = steam / "common" / install
    if not os.access(game / LAUNCHER, os.X_OK):
        raise ValueError(
            f"Mac game launcher missing or not executable: {game / LAUNCHER}"
        )
    workshop = steam / "workshop/content" / APP_ID
    roots = {"game": game, f"profile/Saves/{world.as_posix()}": save}
    if workshop.exists():
        roots["workshop"] = workshop
    for name in PROFILE_PATHS:
        if (profile / name).exists() or (profile / name).is_symlink():
            roots[f"profile/{name}"] = profile / name
    tree = layout(roots)
    stamp, size = source_state(tree)
    workshop_acf = steam / "workshop" / f"appworkshop_{APP_ID}.acf"
    installed = {}
    if workshop_acf.exists():
        catalog = steam_manifest(workshop_acf, "AppWorkshop")
        if catalog["appid"] != APP_ID:
            raise ValueError("Wrong Workshop manifest for this game")
        installed = catalog.get("WorkshopItemsInstalled", {})
    source, enabled, maps = saved_order(save, profile / "mods")
    missing_items = sorted(
        set(installed) - {p.name for p in workshop.glob("*") if p.is_dir()}
    )
    providers, issues = mod_coverage(workshop, profile, enabled)
    lock = {
        "format": 1,
        "platform": "macOS",
        "steam_app_id": APP_ID,
        "build_id": app["buildid"],
        "depots": {k: v["manifest"] for k, v in app.get("InstalledDepots", {}).items()},
        "mounted_branch": app.get("MountedConfig", {}).get("BetaKey"),
        "configured_branch": app.get("UserConfig", {}).get("BetaKey"),
        "workshop_items": {
            p.name: installed.get(p.name, {}).get("manifest")
            for p in sorted(workshop.glob("*"))
            if p.is_dir() and p.name.isdecimal()
        },
        "save": world.as_posix(),
        "save_source": "latest completed zombie-saver backup",
        "backup_directory_modified_utc": datetime.fromtimestamp(
            save.stat().st_mtime, timezone.utc
        ).isoformat(),
        "mod_selection_source": source,
        "enabled_mods": enabled,
        "enabled_mod_providers": providers,
        "maps": maps,
        "recovery_issues": issues,
        "workshop_items_listed_without_files": missing_items,
    }
    protected = [
        MAC_STEAM,
        steam,
        saves,
        save,
        *roots.values(),
        *(backups / f"{world.name}.{n}" for n in range(1, 10)),
    ]
    return roots, lock, stamp, size, protected


def copy(source, dest, *, clone=False):
    dest.parent.mkdir(parents=True, exist_ok=True)
    # ditto preserves the Mac app's executables, bundle links, ACLs and resource forks.
    options = ["--clone"] if clone else []
    subprocess.run(
        [
            "/usr/bin/ditto",
            "--rsrc",
            "--extattr",
            "--acl",
            *options,
            str(source),
            str(dest),
        ],
        check=True,
    )


def new_path(destination, protected):
    dest = Path(destination).expanduser().absolute()
    if os.path.lexists(dest):
        raise ValueError(f"Destination already exists: {dest}")
    dest = dest.resolve()
    if any(dest.is_relative_to(Path(root).resolve()) for root in protected):
        raise ValueError(
            "Choose a destination outside the snapshot, Steam installation and source data"
        )
    return dest


@contextmanager
def new_directory(destination, protected):
    dest = new_path(destination, protected)
    with tempfile.TemporaryDirectory(prefix=".zombie-saver-", dir=dest.parent) as tmp:
        stage = Path(tmp) / "staging"
        stage.mkdir(mode=0o700)
        yield stage
        stage.chmod(0o700)
        # Darwin RENAME_EXCL publishes atomically even if another job chose the same name.
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renamex_np(os.fsencode(stage), os.fsencode(dest), 0x4) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(dest))


def check_metadata(folder):
    for name in (LOCK, LOCK_SUM, INDEX, RECOVERY_HELPER):
        if (folder / name).is_symlink() or not (folder / name).is_file():
            raise ValueError(f"Expected a snapshot file: {name}")
    if (folder / LOCK_SUM).read_text(encoding="ascii") != file_hash(
        folder / LOCK
    ) + "\n":
        raise ValueError(f"Snapshot metadata has changed: {LOCK}")
    lock = json.loads((folder / LOCK).read_text(encoding="utf-8"))
    if (
        not isinstance(lock, dict)
        or lock.get("format") != 1
        or lock.get("steam_app_id") != APP_ID
    ):
        raise ValueError("Unsupported zombie-saver snapshot format")
    if file_hash(folder / INDEX) != lock["files_sha256"]:
        raise ValueError(f"Snapshot file list has changed: {INDEX}")
    if file_hash(folder / RECOVERY_HELPER) != lock["recovery_helper_sha256"]:
        raise ValueError(f"Snapshot recovery helper has changed: {RECOVERY_HELPER}")
    payload = folder / "payload"
    if not payload.is_dir() or payload.is_symlink():
        raise ValueError("Missing snapshot payload directory")
    return lock


def tracked_index_rows(rows):
    """Read older indexes that included regular Finder metadata files."""
    for row in rows:
        name, kind, *_ = json.loads(row)
        if kind == "file" and name.rsplit("/", 1)[-1] == FINDER_METADATA:
            continue
        yield row


def verify_payload(folder, payload):
    with (folder / INDEX).open("rb") as saved:
        for expected, actual in itertools.zip_longest(
            tracked_index_rows(saved), inventory(payload)
        ):
            if expected == actual:
                continue
            wanted = json.loads(expected)[0] if expected is not None else None
            found = json.loads(actual)[0] if actual is not None else None
            if wanted == found:
                raise ValueError(f"Snapshot content differs at {wanted}")
            # entries() walks in depth-first order, sorting each directory by name.
            if found is None or (
                wanted is not None and wanted.split("/") < found.split("/")
            ):
                raise ValueError(f"Missing snapshot entry: {wanted}")
            raise ValueError(f"Unexpected snapshot entry: {found}")


def verify(folder):
    check_metadata(folder)
    verify_payload(folder, folder / "payload")


def same_capture_metadata(saved, current):
    """Match capture inputs even if Finder touched the save directory."""
    return all(
        saved.get(key) == value
        for key, value in current.items()
        if key != "backup_directory_modified_utc"
    )


def already_frozen(previous, lock, digest, use_existing):
    saved = check_metadata(previous)
    if not use_existing or not same_capture_metadata(saved, lock):
        return False
    if saved["files_sha256"] != digest:
        previous_digest = hashlib.sha256()
        with (previous / INDEX).open("rb") as rows:
            for row in tracked_index_rows(rows):
                previous_digest.update(row)
        if previous_digest.hexdigest() != digest:
            return False
    verify_payload(previous, previous / "payload")
    return True


def destinations(args, lock):
    library = backup_directory() / "Frozen Builds"
    world = Path(lock["save"]).name
    if args.destination is None:
        library.mkdir(mode=0o700, exist_ok=True)
        local_time = datetime.now().astimezone().strftime("%Y-%m-%d_%H%M%S.%f")
        dest = library / f"{world}-{local_time}-build-{lock['build_id']}"
    else:
        dest = args.destination.expanduser()
    previous = args.previous
    if previous is None and dest.parent.resolve() == library.resolve():
        pattern = re.compile(
            re.escape(world) + r"-\d{4}-\d\d-\d\d_\d{6}\.\d{6}-build-\d+"
        )
        previous = next(
            (
                p
                for p in sorted(library.iterdir(), reverse=True)
                if pattern.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
            ),
            None,
        )
    return dest, previous.expanduser().resolve(strict=True) if previous else None


def copy_payload(roots, dest, previous):
    if previous and previous.stat().st_dev == dest.stat().st_dev:
        print(
            f"Reusing {previous.name}; checking changed files with rsync…", flush=True
        )
    else:
        previous = None
        print("Copying the game, mods and profile…", flush=True)
    for relative, source in roots.items():
        target = dest / "payload" / relative
        baseline = previous / "payload" / relative if previous else None
        if (
            baseline
            and source.is_dir()
            and baseline.is_dir()
            and not baseline.is_symlink()
        ):
            if not baseline.resolve(strict=True).is_relative_to(previous / "payload"):
                raise ValueError(f"Invalid previous checkpoint path: {relative}")
            # APFS clones have their own inode. Editing either snapshot cannot
            # modify the other. Rsync may delete files only in this private stage.
            copy(baseline, target, clone=True)
            subprocess.run(
                [
                    "/usr/bin/rsync",
                    "--rsync-path=/usr/bin/rsync",
                    "-acE",
                    "--delete",
                    str(source) + "/",
                    str(target) + "/",
                ],
                check=True,
            )
        else:
            copy(source, target, clone=True)


def assert_steady(steam, roots, lock, stamp):
    again_roots, again_lock, again_stamp, _, _ = capture_inputs(steam)
    if (
        roots != again_roots
        or stamp != again_stamp
        or not same_capture_metadata(lock, again_lock)
    ):
        raise ValueError(
            "Source files or Steam versions changed during capture. Retry once they are idle."
        )


def snapshot(args):
    steam = args.steamapps.expanduser().resolve()
    roots, lock, stamp, size, protected = capture_inputs(steam)
    print(
        f"Steam build {lock['build_id']} | {lock['save']} | {len(lock['enabled_mods'])} enabled mods | "
        f"{len(lock['workshop_items'])} Workshop items | {size / 1024**3:.2f} GiB",
        flush=True,
    )
    for issue in lock["recovery_issues"]:
        print(f"Recovery issue: {issue}", file=sys.stderr)
    if lock["workshop_items_listed_without_files"]:
        print(
            "Workshop lists these items without local files: "
            + ", ".join(lock["workshop_items_listed_without_files"]),
            file=sys.stderr,
        )
    if args.dry_run:
        return
    dest, previous = destinations(args, lock)
    if previous:
        protected.append(previous)
    dest = new_path(dest, protected)
    with tempfile.TemporaryFile() as expected:
        print("Hashing the installed files and completed save backup…", flush=True)
        digest = hashlib.sha256()
        for row in inventory(layout(roots)):
            digest.update(row)
            expected.write(row)
        try:
            identical = previous and already_frozen(
                previous, lock, digest.hexdigest(), args.destination is None
            )
        except (OSError, ValueError, KeyError) as exc:
            if args.previous:
                raise
            print(
                f"{previous.name}: {exc}. Making a fresh checkpoint.", file=sys.stderr
            )
            previous, identical = None, False
        if identical:
            assert_steady(steam, roots, lock, stamp)
            print(f"Already verified and up to date: {previous}")
            return
        with new_directory(dest, protected) as stage:
            expected.seek(0)
            with (stage / INDEX).open("wb") as out:
                shutil.copyfileobj(expected, out)
            copy_payload(roots, stage, previous)
            assert_steady(steam, roots, lock, stamp)
            copy(Path(__file__).resolve(), stage / RECOVERY_HELPER)
            lock["created_utc"] = datetime.now(timezone.utc).isoformat()
            lock["files_sha256"] = digest.hexdigest()
            lock["recovery_helper_sha256"] = file_hash(stage / RECOVERY_HELPER)
            (stage / LOCK).write_text(
                json.dumps(lock, indent=2) + "\n", encoding="utf-8"
            )
            (stage / LOCK_SUM).write_text(
                file_hash(stage / LOCK) + "\n", encoding="ascii"
            )
            print("Verifying the copy against the source hashes…", flush=True)
            verify(stage)
    print(f"Verified snapshot: {dest}")


def restore(archive, dest):
    archive = archive.expanduser().resolve(strict=True)
    with new_directory(
        dest, [archive, saves_directory(), steamapps_directory(), MAC_STEAM]
    ) as stage:
        lock = check_metadata(archive)
        payload = archive / "payload"
        issues = lock["recovery_issues"]
        if issues:
            raise ValueError("Offline recovery needs attention:\n" + "\n".join(issues))
        copy(payload, stage)
        # Check the actual restored bytes before adding anything to the playable copy.
        verify_payload(archive, stage)
        profile = stage / "profile"
        mods = profile / "mods"
        mods.mkdir(exist_ok=True)
        _, packaged = mod_sources(stage / "workshop", profile)
        for folder in packaged:
            # Physical local folders work with game scanners that skip directory links.
            # On APFS ditto can share their storage with this copy's Workshop files.
            source = folder.resolve(strict=True)
            target = mods / folder.name
            copy(source, target, clone=True)
            for expected, actual in itertools.zip_longest(
                inventory(source), inventory(target)
            ):
                if expected != actual:
                    raise ValueError(
                        f"Local mod differs from its archived files: {folder.name}"
                    )
        command = stage / "Play Zomboid.command"
        command.write_text(PLAY, encoding="utf-8")
        command.chmod(0o755)
    print(f"Restored independent copy. Launch {dest / 'Play Zomboid.command'}")


def main():
    parser = argparse.ArgumentParser(prog="zombie-saver")
    subs = parser.add_subparsers(dest="command", required=True)
    cap = subs.add_parser(
        "snapshot",
        description="Freeze the Mac installation, mods and latest completed save backup.",
    )
    cap.add_argument(
        "destination",
        type=Path,
        nargs="?",
        help="new directory (default: dated checkpoint under the backup folder's Frozen Builds)",
    )
    cap.add_argument(
        "--previous",
        type=Path,
        help="seed from a prior snapshot (automatic for dated checkpoints in Frozen Builds)",
    )
    cap.add_argument(
        "--dry-run",
        action="store_true",
        help="inspect the installation and mod coverage without copying",
    )
    cap.add_argument(
        "--steamapps",
        type=Path,
        default=steamapps_directory(),
        help="Steam library containing app 108600",
    )
    check = subs.add_parser("verify-snapshot")
    check.add_argument("snapshot", type=Path)
    rec = subs.add_parser(
        "restore-snapshot",
        description="Make a separate playable Mac installation and profile.",
    )
    rec.add_argument("snapshot", type=Path)
    rec.add_argument(
        "destination", type=Path, help="new directory in an existing parent"
    )
    args = parser.parse_args()
    if args.command == "snapshot":
        snapshot(args)
    elif args.command == "verify-snapshot":
        verify(args.snapshot.expanduser().resolve(strict=True))
        print(f"Verified snapshot: {args.snapshot}")
    else:
        restore(args.snapshot, args.destination)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as exc:
        sys.exit(f"zombie-saver: {exc}")
