"""Run with python3 -m unittest discover -s tests -p 'test_zombie_saver*.py' on macOS."""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

COMMAND = Path(__file__).resolve().parents[1] / ".bin/zombie-saver"
LAUNCHER = "Project Zomboid.app/Contents/MacOS/JavaAppLauncher"


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    return path


def snapshot_module():
    spec = importlib.util.spec_from_file_location(
        "snapshot_tool", COMMAND.with_name("zombie_saver_snapshot.py")
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.steam = self.base / "Steam Library/steamapps"
        self.game = self.steam / "common/ProjectZomboid"
        self.workshop = self.steam / "workshop/content/108600"
        self.profile = self.base / "live"
        self.backups = self.base / "rolling backups"
        self.save = self.backups / "World"
        self.archive = self.base / "locked $world"
        self.restore = self.base / "play again; safely"
        self.env = dict(
            os.environ,
            ZOMBOID_STEAMAPPS_DIR=str(self.steam),
            ZOMBOID_SAVES_DIR=str(self.profile / "Saves"),
            ZOMBOID_BACKUP_DIR=str(self.backups),
        )
        put(self.game / LAUNCHER, '#!/bin/sh\nprintf "%s\\n" "$@"\n').chmod(0o755)
        put(self.game / "runtime/Versions/1/lib", "bundled runtime")
        (self.game / "runtime/Current").symlink_to(
            "Versions/1", target_is_directory=True
        )
        self.acf = put(
            self.steam / "appmanifest_108600.acf",
            """
            "AppState" { "appid" "108600" "StateFlags" "4" "buildid" "1234"
            "installdir" "ProjectZomboid" "LastOwner" "private-account"
            "MountedConfig" { "BetaKey" "pre-release" } "UserConfig" { "BetaKey" "public" }
            "InstalledDepots" { "108601" { "manifest" "9876" } } }
        """,
        )
        put(
            self.steam / "workshop/appworkshop_108600.acf",
            """
            "AppWorkshop" { "appid" "108600" "WorkshopItemsInstalled"
            { "101" { "manifest" "789" } "202" { "manifest" "765" } } }
        """,
        )
        put(self.workshop / "101/mods/Bundled/42.22/mod.info", "id=FromWorkshop\n")
        put(self.workshop / "101/mods/Bundled/common/media/asset", "shared")
        put(self.workshop / "202/mods/Optional/mod.info", "id=Unused\n")
        put(self.profile / "mods/Handmade/mod.info", "id=Handmade\n")
        put(self.profile / "mods/default.txt", "mods\n{\n    mod = Unused,\n}\n")
        put(self.profile / "Lua/config.txt", "mod preference")
        self.mods = "mods\n{\n    mod = \\FromWorkshop,\n    mod = Handmade,\n}\nmaps\n{\n    map = Two Towns,\n}\n"
        put(self.save / "mods.txt", self.mods)
        put(self.save / "map_ver.bin", "saved version")
        put(self.save / "entity_data.bin", "previous checkpoint")
        put(self.profile / "Saves/Sandbox/World/map_ver.bin", "unfinished live turn")
        (self.profile / "current").symlink_to("Saves/Sandbox/World")

    def cli(self, *args, ok=True):
        p = subprocess.run(
            [str(COMMAND), *map(str, args)],
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
        )
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        else:
            self.assertNotEqual(p.returncode, 0, p.stdout)
        return p.stdout + p.stderr

    def test_independent_recovery_with_spaces_and_no_live_install(self):
        self.cli("snapshot", self.archive)
        lock = json.loads((self.archive / "snapshot.lock.json").read_text())
        self.assertEqual(lock["build_id"], "1234")
        self.assertEqual(
            (lock["mounted_branch"], lock["configured_branch"]),
            ("pre-release", "public"),
        )
        self.assertEqual(lock["depots"], {"108601": "9876"})
        self.assertEqual(lock["workshop_items"], {"101": "789", "202": "765"})
        self.assertEqual(lock["enabled_mods"], ["FromWorkshop", "Handmade"])
        self.assertEqual(
            lock["enabled_mod_providers"]["FromWorkshop"], ["workshop/101/mods/Bundled"]
        )
        self.assertEqual(lock["maps"], ["Two Towns"])
        self.assertNotIn("private-account", json.dumps(lock))
        for original in (self.steam, self.profile, self.backups):
            shutil.rmtree(original)
        self.cli("verify-snapshot", self.archive)
        # A copy of the matching restoration tool travels with the archive.
        subprocess.run(
            [
                "/usr/bin/python3",
                "-IB",
                str(self.archive / "recover.py"),
                "restore-snapshot",
                str(self.archive),
                str(self.restore),
            ],
            check=True,
            env=self.env,
            capture_output=True,
        )
        user = self.restore / "profile"
        self.assertEqual(
            (user / "Saves/Sandbox/World/map_ver.bin").read_text(), "saved version"
        )
        self.assertEqual((user / "Saves/Sandbox/World/mods.txt").read_text(), self.mods)
        self.assertEqual(
            (user / "mods/Bundled/common/media/asset").read_text(), "shared"
        )
        self.assertTrue((user / "mods/Bundled/42.22/mod.info").is_file())
        self.assertFalse((user / "mods/Bundled").is_symlink())
        self.assertEqual(self.restore.stat().st_mode & 0o777, 0o700)
        self.assertTrue((user / "mods/Handmade/mod.info").is_file())
        self.assertTrue((user / "mods/Optional/mod.info").is_file())
        self.assertEqual((user / "Lua/config.txt").read_text(), "mod preference")
        self.assertEqual(
            (self.restore / "game/runtime/Current/lib").read_text(), "bundled runtime"
        )
        args = subprocess.check_output(
            [str(self.restore / "Play Zomboid.command")], text=True
        )
        self.assertIn("-nosteam", args.splitlines())
        self.assertIn(f"-cachedir={user}", args.splitlines())
        self.assertIn("-modfolders\nmods\n", args)
        (user / "Saves/Sandbox/World/map_ver.bin").write_text("new turn")
        self.cli("verify-snapshot", self.archive)

    def test_dry_run_and_missing_completed_backup(self):
        self.assertIn("1234", self.cli("snapshot", "--dry-run", self.archive))
        self.assertFalse(self.archive.exists())
        shutil.rmtree(self.save)
        self.assertIn("backup", self.cli("snapshot", self.archive, ok=False).lower())
        self.assertFalse(self.archive.exists())

    def test_detects_tampering_and_never_publishes_bad_restore(self):
        self.cli("snapshot", self.archive)
        asset = self.archive / "payload/workshop/101/mods/Bundled/common/media/asset"
        asset.write_text("spoilt")
        self.assertIn("asset", self.cli("verify-snapshot", self.archive, ok=False))
        self.cli("restore-snapshot", self.archive, self.restore, ok=False)
        self.assertFalse(self.restore.exists())

    def test_extra_files_and_executable_mode_are_verified(self):
        self.cli("snapshot", self.archive)
        extra = put(self.archive / "payload/game/unexpected", "extra")
        self.cli("verify-snapshot", self.archive, ok=False)
        extra.unlink()
        (self.archive / "payload/game" / LAUNCHER).chmod(0o644)
        self.cli("verify-snapshot", self.archive, ok=False)

    def test_finder_changes_in_a_legacy_checkpoint_allow_verify_restore_and_reuse(self):
        self.cli("snapshot")
        (archive,) = (self.backups / "Frozen Builds").iterdir()
        index = archive / "files.jsonl"
        # Older v1 inventories also hashed Finder's folder view settings.
        rows = [json.loads(line) for line in index.read_bytes().splitlines()]
        for name in ("game/.DS_Store", "profile/Saves/Sandbox/World/.DS_Store"):
            rows.append([name, "file", 0o644, 4, hashlib.sha256(b"view").hexdigest()])
        rows.sort(key=lambda row: row[0].split("/"))
        index.write_text(
            "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
        )
        lock = archive / "snapshot.lock.json"
        metadata = json.loads(lock.read_text())
        metadata["files_sha256"] = hashlib.sha256(index.read_bytes()).hexdigest()
        lock.write_text(json.dumps(metadata))
        (archive / "snapshot.lock.sha256").write_text(
            hashlib.sha256(lock.read_bytes()).hexdigest() + "\n"
        )

        payload = archive / "payload"
        put(payload / ".DS_Store", "new top-level Finder settings")
        put(payload / "game/.DS_Store", "changed view")
        # The other recorded Finder file is absent from the payload.
        put(payload / "workshop/101/mods/Bundled/common/.DS_Store", "new nested view")
        self.cli("verify-snapshot", archive)
        self.cli("restore-snapshot", archive, self.restore)
        self.assertEqual(
            (self.restore / "profile/mods/Bundled/common/media/asset").read_text(),
            "shared",
        )
        self.assertIn("Already verified", self.cli("snapshot"))
        self.assertEqual(
            hashlib.sha256(index.read_bytes()).hexdigest(), metadata["files_sha256"]
        )

        asset = payload / "workshop/101/mods/Bundled/common/media/asset"
        asset.write_text("actual damage")
        self.assertIn(
            "workshop/101/mods/Bundled/common/media/asset",
            self.cli("verify-snapshot", archive, ok=False),
        )

    def test_finder_edits_during_and_after_capture_do_not_change_the_checkpoint(self):
        helper = snapshot_module()
        with patch.dict(os.environ, self.env):
            roots, lock, stamp, _, _ = helper.capture_inputs(self.steam)
            put(self.game / ".DS_Store", "game view")
            put(self.save / ".DS_Store", "save view")
            helper.assert_steady(self.steam, roots, lock, stamp)
        self.cli("snapshot")
        (archive,) = (self.backups / "Frozen Builds").iterdir()
        self.assertNotIn(b".DS_Store", (archive / "files.jsonl").read_bytes())
        (self.save / ".DS_Store").unlink()
        self.assertIn("Already verified", self.cli("snapshot"))

    def test_only_regular_finder_files_are_ignored(self):
        self.cli("snapshot", self.archive)
        root = self.archive / "payload"
        special = root / ".DS_Store"
        special.mkdir()
        self.assertIn(
            "Unexpected snapshot entry: .DS_Store",
            self.cli("verify-snapshot", self.archive, ok=False),
        )
        special.rmdir()
        special.symlink_to("game")
        self.assertIn(
            "Unexpected snapshot entry: .DS_Store",
            self.cli("verify-snapshot", self.archive, ok=False),
        )
        special.unlink()
        extra = put(root / "game/.DS_Store.bak", "other hidden file")
        self.assertIn(
            "Unexpected snapshot entry: game/.DS_Store.bak",
            self.cli("verify-snapshot", self.archive, ok=False),
        )
        extra.unlink()
        (root / "game/runtime/Versions/1/lib").unlink()
        self.assertIn(
            "Missing snapshot entry: game/runtime/Versions/1/lib",
            self.cli("verify-snapshot", self.archive, ok=False),
        )

    def test_mac_resource_fork_is_copied_and_checked(self):
        asset = self.game / "runtime/Versions/1/lib"
        (asset / "..namedfork/rsrc").write_bytes(b"archived fork")
        self.cli("snapshot", self.archive)
        frozen = self.archive / "payload/game/runtime/Versions/1/lib"
        fork = frozen / "..namedfork/rsrc"
        self.assertEqual(fork.read_bytes(), b"archived fork")
        fork.write_bytes(b"modified fork")
        self.assertIn(
            "runtime/Versions/1/lib",
            self.cli("verify-snapshot", self.archive, ok=False),
        )

    def test_existing_and_recursive_destinations_are_refused(self):
        self.archive.mkdir()
        self.cli("snapshot", self.archive, ok=False)
        self.assertEqual(list(self.archive.iterdir()), [])
        self.cli("snapshot", self.game / "oops", ok=False)
        self.assertFalse((self.game / "oops").exists())
        self.cli("snapshot", self.restore)
        self.cli("restore-snapshot", self.restore, self.archive, ok=False)
        self.cli("restore-snapshot", self.restore, self.restore / "nested", ok=False)

    def test_external_links_and_unavailable_mods_are_reported(self):
        link = self.workshop / "101/outside"
        link.symlink_to(self.profile / "mods")
        self.cli("snapshot", self.archive, ok=False)
        self.assertFalse(self.archive.exists())
        link.unlink()
        (self.save / "mods.txt").write_text("mods\n{\n mod = MissingMod,\n}\n")
        self.assertIn("MissingMod", self.cli("snapshot", self.archive))
        self.cli("verify-snapshot", self.archive)
        self.assertIn(
            "MissingMod",
            self.cli("restore-snapshot", self.archive, self.restore, ok=False),
        )
        self.assertFalse(self.restore.exists())

    def test_duplicate_mod_folders_never_overwrite_each_other(self):
        put(self.workshop / "202/mods/Bundled/mod.info", "id=DifferentMod\n")
        self.assertIn("Bundled", self.cli("snapshot", self.archive))
        self.assertIn(
            "Bundled",
            self.cli("restore-snapshot", self.archive, self.restore, ok=False),
        )
        self.assertFalse(self.restore.exists())

    def test_refuses_in_progress_steam_install(self):
        self.acf.write_text(
            self.acf.read_text().replace('"StateFlags" "4"', '"StateFlags" "1024"')
        )
        self.cli("snapshot", self.archive, ok=False)
        self.assertFalse(self.archive.exists())

    def test_changed_build_metadata_and_unknown_format(self):
        self.cli("snapshot", self.archive)
        lock = self.archive / "snapshot.lock.json"
        lock.write_text(lock.read_text().replace('"1234"', '"1235"'))
        self.assertIn(lock.name, self.cli("verify-snapshot", self.archive, ok=False))
        data = json.loads(lock.read_text())
        data["format"] = 27
        lock.write_text(json.dumps(data))
        (self.archive / "snapshot.lock.sha256").write_text(
            hashlib.sha256(lock.read_bytes()).hexdigest() + "\n"
        )
        self.assertIn(
            "Unsupported", self.cli("verify-snapshot", self.archive, ok=False)
        )

    def test_profile_default_and_locally_staged_mod(self):
        (self.save / "mods.txt").unlink()
        put(
            self.profile / "Workshop/Mine/Contents/mods/Staged/common/mod.info",
            "id=MyMod\n",
        )
        (self.profile / "mods/default.txt").write_text("mods\n{\n mod = MyMod,\n}\n")
        self.cli("snapshot", self.archive)
        lock = json.loads((self.archive / "snapshot.lock.json").read_text())
        self.assertEqual(lock["mod_selection_source"], "profile default")
        self.assertEqual(
            lock["enabled_mod_providers"]["MyMod"],
            ["profile/Workshop/Mine/Contents/mods/Staged"],
        )
        self.cli("restore-snapshot", self.archive, self.restore)
        self.assertTrue(
            (self.restore / "profile/mods/Staged/common/mod.info").is_file()
        )

    def test_update_during_capture_cleans_up_and_can_be_retried(self):
        helper = snapshot_module()
        original_copy = helper.copy

        def update_during_copy(src, dst, **kwargs):
            original_copy(src, dst, **kwargs)
            if src == self.game:
                self.acf.write_text(self.acf.read_text().replace("1234", "1235"))

        with (
            patch.dict(os.environ, self.env),
            patch.object(helper, "copy", update_during_copy),
        ):
            args = helper.argparse.Namespace(
                steamapps=self.steam,
                destination=self.archive,
                dry_run=False,
                previous=None,
            )
            with self.assertRaisesRegex(ValueError, "changed during capture"):
                helper.snapshot(args)
        self.assertFalse(self.archive.exists())
        self.assertEqual(list(self.base.glob(".zombie-saver-*")), [])
        self.cli("snapshot", self.archive)

    def test_existing_backup_commands_remain_a_separate_rotation(self):
        live = self.profile / "Saves/Sandbox/World"
        put(live / "entity_data.bin", "first checkpoint")
        self.cli("set-current", "Sandbox/World")
        self.cli("backup")
        self.assertIn("latest", self.cli("list"))
        (live / "entity_data.bin").write_text("second checkpoint")
        self.cli("backup")
        self.cli("restore", "1")
        self.assertEqual((live / "entity_data.bin").read_text(), "first checkpoint")

    def test_incremental_snapshot_updates_removes_and_is_independent(self):
        first = self.archive
        second = self.base / "second freeze"
        asset = self.workshop / "101/mods/Bundled/common/media/asset"
        fork = asset / "..namedfork/rsrc"
        fork.write_bytes(b"first")
        self.cli("snapshot", first)
        timestamp = asset.stat().st_mtime_ns
        asset.write_bytes(b"SHARED")
        fork.write_bytes(b"later")
        os.utime(asset, ns=(timestamp, timestamp))
        (self.game / "runtime/Current").unlink()
        put(self.game / "runtime/new", "new asset")
        self.assertIn("Reusing", self.cli("snapshot", "--previous", first, second))
        self.assertFalse((second / "payload/game/runtime/Current").exists())
        self.assertTrue((second / "payload/game/runtime/new").is_file())
        relative = "payload/workshop/101/mods/Bundled/common/media/asset"
        self.assertEqual((second / relative).read_bytes(), b"SHARED")
        self.assertEqual(
            (second / relative / "..namedfork/rsrc").read_bytes(), b"later"
        )
        self.assertEqual((first / relative).read_bytes(), b"shared")
        common = Path("payload/game") / LAUNCHER
        self.assertNotEqual(
            (first / common).stat().st_ino, (second / common).stat().st_ino
        )
        (first / common).write_text("edited first checkpoint")
        self.cli("verify-snapshot", second)
        shutil.rmtree(first)
        self.cli("restore-snapshot", second, self.restore)
        self.assertEqual(
            (self.restore / "profile/mods/Bundled/common/media/asset").read_bytes(),
            b"SHARED",
        )

    def test_default_location_reuses_last_checkpoint_and_skips_identical_input(self):
        library = self.backups / "Frozen Builds"
        self.cli("snapshot")
        (first,) = library.iterdir()
        self.assertIn("Already verified", self.cli("snapshot"))
        self.assertEqual(list(library.iterdir()), [first])
        (self.save / "entity_data.bin").write_bytes(b"later turn")
        self.assertIn("Reusing", self.cli("snapshot"))
        self.assertEqual(len(list(library.iterdir())), 2)

    def test_damaged_automatic_reference_does_not_block_a_fresh_checkpoint(self):
        library = self.backups / "Frozen Builds"
        self.cli("snapshot")
        (first,) = library.iterdir()
        (first / "payload/game" / LAUNCHER).write_text("damaged reference")
        self.assertIn("fresh checkpoint", self.cli("snapshot"))
        (new,) = (p for p in library.iterdir() if p != first)
        self.cli("verify-snapshot", new)
        self.assertEqual(
            (first / "payload/game" / LAUNCHER).read_text(), "damaged reference"
        )
