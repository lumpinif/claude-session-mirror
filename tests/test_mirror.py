"""Tests for claude_session_mirror. Run: /usr/bin/python3 -m unittest discover -s tests

Every test builds a fake HOME in a temp folder. Nothing touches the real ~/Library.
"""
import importlib, json, os, shutil, subprocess, sys, tempfile, time, unittest, uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "claude_session_mirror.py")
OLD = time.time_ns() - 60 * 10**9  # a settled modification time


def U():
    return str(uuid.uuid4())


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="csm-test-")
        os.environ["HOME"] = self.home
        sys.path.insert(0, ROOT)
        import claude_session_mirror as m
        self.m = importlib.reload(m)
        self.app = os.path.join(self.home, "Library", "Application Support", "Claude")
        self.A, self.B, self.C = self.scope(), self.scope(), self.scope()
        self.signin(self.A)
        self.led = self.m.new_ledger()

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def scope(self):
        d = os.path.join(self.app, "claude-code-sessions", U(), U())
        os.makedirs(d)
        return d

    def signin(self, d):
        acct, org = d.split(os.sep)[-2:]
        with open(os.path.join(self.app, "config.json"), "w") as f:
            json.dump({"lastKnownAccountUuid": acct, "lastActiveOrgUuid": org, "other": "x"}, f)

    def put(self, d, sid, mt=OLD, **fields):
        data = {"sessionId": sid, "cliSessionId": "c-" + sid, "title": "t", "isArchived": False}
        data.update(fields)
        p = os.path.join(d, sid + ".json")
        with open(p, "w") as f:
            json.dump(data, f)
        os.utime(p, ns=(mt, mt))
        return p

    def raw(self, d, name, body, mt=OLD):
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.write(body)
        os.utime(p, ns=(mt, mt))

    def get(self, d, sid):
        p = os.path.join(d, sid + ".json")
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return json.load(f)

    def round(self, dry=False):
        """One loop round as the login item runs it: write every folder but the signed-in one."""
        act = self.m.active_scope()
        all_ = self.m.scopes()
        ctx = self.m.Ctx(dry=dry, to_file=False)
        return self.m.mirror_round(ctx, [d for d in all_ if d != act], all_, self.m.others_allowed(act), led=self.led)

    def conflicts(self):
        """Titles of every version kept before it was replaced."""
        import gzip
        out = []
        for root, _, files in os.walk(self.m.KEPT):
            for f in files:
                if f.endswith(".json.gz"):
                    with gzip.open(os.path.join(root, f)) as fh:
                        out.append(json.load(fh)["title"])
        return sorted(out)


class Copying(Base):
    def test_copies_to_other_accounts_with_same_bytes_time_mode(self):
        p = self.put(self.A, "local_1", title="one")
        self.assertEqual(self.round(), 2)
        for t in (self.B, self.C):
            q = os.path.join(t, "local_1.json")
            with open(p, "rb") as f1, open(q, "rb") as f2:
                self.assertEqual(f1.read(), f2.read())
            self.assertEqual(os.stat(p).st_mtime_ns, os.stat(q).st_mtime_ns)
            self.assertEqual(os.stat(q).st_mode & 0o777, 0o600)

    def test_signed_in_folder_is_never_written(self):
        self.put(self.A, "local_1", mt=OLD, title="old")
        self.put(self.B, "local_1", mt=OLD + 10**9, title="newer in B")
        self.put(self.B, "local_2")
        self.round()
        self.assertEqual(self.get(self.A, "local_1")["title"], "old")
        self.assertIsNone(self.get(self.A, "local_2"))
        self.assertEqual(self.get(self.C, "local_1")["title"], "newer in B")

    def test_newest_copy_anywhere_wins_and_newer_target_is_kept(self):
        self.put(self.A, "local_1", mt=OLD, title="a")
        self.put(self.B, "local_1", mt=OLD + 2 * 10**9, title="b")
        self.put(self.C, "local_1", mt=OLD + 10**9, title="c")
        self.round()
        self.assertEqual(self.get(self.C, "local_1")["title"], "b")
        self.assertEqual(self.get(self.B, "local_1")["title"], "b")

    def test_same_time_same_size_different_content_is_a_conflict(self):
        self.put(self.A, "local_1", title="aaaa")
        self.put(self.B, "local_1", title="bbbb")
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "bbbb")
        self.assertIsNone(self.get(self.C, "local_1"))

    def test_recently_written_copy_waits(self):
        self.put(self.A, "local_1", mt=time.time_ns())
        self.assertEqual(self.round(), 0)
        self.assertIsNone(self.get(self.B, "local_1"))

    def test_invalid_sources_skipped_and_others_still_copy(self):
        self.raw(self.A, "local_bad1.json", "{\"title\":")
        self.raw(self.A, "local_bad2.json", "[1,2]")
        self.raw(self.A, "local_bad3.json", json.dumps({"sessionId": "other", "cliSessionId": "x"}))
        self.raw(self.A, "local_bad4.json", json.dumps({"sessionId": "local_bad4", "cliSessionId": None}))
        os.mkdir(os.path.join(self.A, "local_dir.json"))
        self.put(self.A, "local_good")
        self.round()
        self.assertEqual(sorted(os.listdir(self.B)), ["local_good.json"])

    def test_unreadable_target_is_not_overwritten(self):
        self.put(self.A, "local_1", mt=OLD + 10**9)
        self.raw(self.B, "local_1.json", "{\"something\": \"else\"}", mt=OLD)
        self.round()
        with open(os.path.join(self.B, "local_1.json")) as f:
            self.assertIn("something", f.read())

    def test_other_files_and_non_uuid_folders_untouched(self):
        self.raw(self.A, "scheduled-tasks.json", "{}")
        backup = os.path.join(self.app, "claude-code-sessions", "old-backup", U())
        os.makedirs(backup)
        self.put(self.A, "local_1")
        self.round()
        self.assertFalse(os.path.exists(os.path.join(self.B, "scheduled-tasks.json")))
        self.assertEqual(os.listdir(backup), [])

    def test_deletions_are_not_mirrored(self):
        self.put(self.A, "local_1")
        self.round()
        os.remove(os.path.join(self.A, "local_1.json"))
        self.round()
        self.assertIsNotNone(self.get(self.B, "local_1"))

    def test_dry_run_writes_nothing(self):
        self.put(self.A, "local_1")
        self.assertEqual(self.round(dry=True), 2)
        self.assertEqual(os.listdir(self.B), [])
        self.assertFalse(os.path.exists(self.m.DATA))

    def test_archived_string_false_is_not_archived(self):
        self.put(self.A, "local_1", isArchived="false")
        r = self.m.read_session(os.path.join(self.A, "local_1.json"))
        self.assertEqual(r[0], "ok")
        self.assertFalse(r[3])


class Robustness(Base):
    def test_fifo_and_symlink_are_skipped_without_blocking(self):
        os.mkfifo(os.path.join(self.A, "local_fifo.json"))
        outside = os.path.join(self.home, "outside.json")
        with open(outside, "w") as f:
            json.dump({"sessionId": "local_link", "cliSessionId": "x"}, f)
        os.symlink(outside, os.path.join(self.A, "local_link.json"))
        self.put(self.A, "local_good")
        self.round()
        self.assertEqual(sorted(os.listdir(self.B)), ["local_good.json"])

    def test_deeply_nested_json_does_not_stop_the_round(self):
        self.raw(self.A, "local_deep.json", "[" * 100000 + "]" * 100000)
        self.put(self.A, "local_good")
        self.round()
        self.assertIsNotNone(self.get(self.B, "local_good"))

    def test_future_timestamp_does_not_freeze_the_session(self):
        self.put(self.B, "local_1", mt=time.time_ns() + 86400 * 10**9, title="future")
        self.round()
        self.assertIsNone(self.get(self.C, "local_1"))  # first sight: wait, it may still be written
        for k, (key, t) in list(self.m._future.items()):
            self.m._future[k] = (key, t - 5 * 10**9)  # seen unchanged for a while
        self.round()
        self.assertEqual(self.get(self.C, "local_1")["title"], "future")

    def test_in_place_change_with_restored_time_is_seen(self):
        p = self.put(self.A, "local_1", title="old")
        self.round()
        with open(p, "w") as f:
            json.dump({"sessionId": "local_1", "cliSessionId": "c-local_1", "title": "new"}, f)
        os.utime(p, ns=(OLD, OLD))
        os.remove(os.path.join(self.B, "local_1.json"))
        os.remove(os.path.join(self.C, "local_1.json"))
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "new")

    def test_unwritable_target_does_not_block_others(self):
        self.put(self.A, "local_1")
        os.chmod(self.B, 0o500)
        try:
            self.round()
        finally:
            os.chmod(self.B, 0o700)
        self.assertIsNotNone(self.get(self.C, "local_1"))

    def test_target_replaced_after_check_is_not_overwritten(self):
        tp = os.path.join(self.B, "local_1.json")
        self.put(self.B, "local_1", mt=OLD, title="old")
        expect = self.m._key(os.lstat(tp))
        self.raw(self.B, "local_1.json", "something else", mt=OLD)  # replaced meanwhile, same old time
        ok = self.m.write_atomic(tp, b"{}", OLD + 10**9, lambda: True, expect)
        self.assertFalse(ok)
        with open(tp) as f:
            self.assertEqual(f.read(), "something else")


class Ledger(Base):
    def test_edit_on_a_stale_copy_keeps_the_other_version(self):
        # A, B, C in sync. A renames; the user switches to B before B received it, and works there.
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="before")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="A rename")
        self.signin(self.B)
        self.round()
        self.assertEqual(self.get(self.C, "local_1")["title"], "A rename")
        self.put(self.B, "local_1", mt=OLD + 2 * 10**9, title="B edit on old copy")
        self.round()
        self.assertEqual(self.get(self.A, "local_1")["title"], "B edit on old copy")
        self.assertEqual(self.conflicts(), ["A rename", "before"])  # nothing lost silently

    def test_clean_change_wins_even_with_an_older_clock(self):
        self.put(self.A, "local_1", mt=OLD, title="v1")
        self.put(self.B, "local_1", mt=OLD, title="v1")
        self.put(self.C, "local_1", mt=OLD, title="v1")
        self.round()
        self.put(self.A, "local_1", mt=OLD - 3600 * 10**9, title="v2")  # clock went back
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "v2")
        self.assertEqual(self.conflicts(), ["v1"])  # only the replaced older version

    def test_two_changes_since_sync_newest_wins_other_saved(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.put(self.B, "local_1", mt=OLD + 10**9, title="from B")
        self.put(self.C, "local_1", mt=OLD + 2 * 10**9, title="from C")
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "from C")
        self.assertEqual(self.conflicts(), ["from B"])

    def test_catching_up_is_not_a_conflict(self):
        self.put(self.A, "local_1", mt=OLD, title="v1")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="v2")
        self.round()
        self.signin(self.B)
        self.round()
        self.signin(self.C)
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "v2")
        self.assertEqual(self.conflicts(), ["v1"])  # only the replaced older version

    def test_cli_keeps_history_between_runs(self):
        self.put(self.A, "local_1", mt=OLD, title="v1")
        env = dict(os.environ, HOME=self.home)
        run = lambda: subprocess.run(["/usr/bin/python3", SCRIPT], capture_output=True, text=True, env=env)
        self.assertEqual(run().returncode, 0)
        self.put(self.A, "local_1", mt=OLD - 10**9, title="v2")  # older clock, still a clean change
        r = run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.get(self.B, "local_1")["title"], "v2")


class RoundFour(Base):
    def test_save_after_the_scan_is_not_overwritten(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="source")
        act = self.m.active_scope()
        all_ = self.m.scopes()
        hit = {"done": False}

        def allowed(d):
            if d == self.B and not hit["done"]:
                hit["done"] = True  # the app saves B right after the scan
                self.put(self.B, "local_1", mt=OLD + 2 * 10**9, title="B saved meanwhile")
            return d != act

        self.m.mirror_round(self.m.Ctx(to_file=False), [self.B, self.C], all_, allowed, led=self.led)
        self.assertEqual(self.get(self.B, "local_1")["title"], "B saved meanwhile")

    def test_first_merge_keeps_every_divergent_copy(self):
        self.put(self.A, "local_1", mt=OLD + 3 * 10**9, title="from A")
        self.put(self.B, "local_1", mt=OLD + 2 * 10**9, title="from B")
        self.put(self.C, "local_1", mt=OLD + 1 * 10**9, title="from C")
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run(["/usr/bin/python3", SCRIPT, "--merge", "--force"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.get(self.C, "local_1")["title"], "from A")
        self.assertEqual(self.conflicts(), ["from B", "from C"])

    def test_unlistable_folder_stops_the_round(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.signin(self.B)
        self.put(self.A, "local_1", mt=OLD + 10**9, title="latest")
        os.chmod(self.A, 0o300)
        try:
            self.assertEqual(self.round(), 0)
        finally:
            os.chmod(self.A, 0o700)
        self.round()
        self.assertEqual(self.get(self.A, "local_1")["title"], "latest")
        self.assertEqual(self.get(self.C, "local_1")["title"], "latest")

    def test_cleanup_only_removes_its_own_temp_names(self):
        mine = self.m.TMP_PREFIX + "abcd1234"
        for name in (".state-user-note", ".mirror-usernote", mine, mine + ".keep"):
            self.raw(self.B, name, "x", mt=OLD)
        self.m.clean_temp([self.B])
        self.assertEqual(sorted(os.listdir(self.B)), sorted([".mirror-usernote", ".state-user-note", mine + ".keep"]))

    def test_unknown_archive_value_keeps_index_entry(self):
        self.raw(self.B, "archived-sessions.idx", json.dumps({"v": 1, "archived": ["local_1"]}))
        self.put(self.B, "local_1", isArchived="maybe")
        self.m.sync_idx(self.B, self.m.Ctx(to_file=False), lambda: True, quiet=False)
        with open(os.path.join(self.B, "archived-sessions.idx")) as f:
            self.assertEqual(json.load(f)["archived"], ["local_1"])

    def test_index_of_unknown_version_left_alone(self):
        self.raw(self.B, "archived-sessions.idx", json.dumps({"v": 99, "archived": ["local_1"]}))
        self.put(self.B, "local_1", isArchived=False)
        self.assertFalse(self.m.sync_idx(self.B, self.m.Ctx(to_file=False), lambda: True, quiet=False))

    def test_nan_is_not_a_session(self):
        self.raw(self.A, "local_1.json", '{"sessionId":"local_1","cliSessionId":"x","n":NaN}')
        self.assertEqual(self.m.read_session(os.path.join(self.A, "local_1.json"))[0], "invalid")

    def test_merge_dry_run_counts_the_missing_signed_in_folder(self):
        shutil.rmtree(self.A)
        self.put(self.B, "local_1")
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run(["/usr/bin/python3", SCRIPT, "--merge", "--force", "--dry-run"],
                           capture_output=True, text=True, env=env)
        self.assertIn("2 change(s) would be done", r.stdout)
        self.assertFalse(os.path.exists(self.A))

    def test_one_off_reports_failure(self):
        self.put(self.A, "local_1")
        os.chmod(self.B, 0o500)
        try:
            env = dict(os.environ, HOME=self.home)
            r = subprocess.run(["/usr/bin/python3", SCRIPT], capture_output=True, text=True, env=env)
        finally:
            os.chmod(self.B, 0o700)
        self.assertEqual(r.returncode, 1)


class GeminiTwo(Base):
    def test_going_back_to_an_older_version_keeps_the_latest(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="V1")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="V2")
        self.signin(self.B)
        self.round()  # V2 reaches C; B is signed in
        self.signin(self.C)
        self.round()  # V2 reaches B
        self.put(self.B, "local_1", mt=OLD, title="V1")  # an old copy written back
        self.signin(self.A)
        self.round()
        self.assertIn("V2", self.conflicts())


class RoundFive(Base):
    def test_version_in_one_folder_only_is_not_treated_as_mirrored(self):
        self.signin(self.B)
        shutil.rmtree(self.C)
        self.put(self.A, "local_1", mt=OLD, title="only in A")
        self.assertEqual(self.round(), 0)  # B is signed in: no copy made
        os.rename(self.A, self.A + "-away")  # A drops out of discovery for a while
        self.put(self.B, "local_1", mt=OLD + 10**9, title="B replacement")
        self.round()
        os.rename(self.A + "-away", self.A)
        self.round()
        self.assertEqual(self.get(self.A, "local_1")["title"], "B replacement")
        self.assertEqual(self.conflicts(), ["only in A"])

    def test_damaged_backup_is_not_trusted(self):
        import gzip, hashlib
        ctx = self.m.Ctx(to_file=False)
        h = hashlib.sha256(b"content").hexdigest()
        p = self.m.keep_version(ctx, "local_1.json", b"content", h)
        open(p, "w").close()  # truncated
        q = self.m.keep_version(ctx, "local_1.json", b"content", h)
        self.assertNotEqual(p, q)
        with gzip.open(q) as f:
            self.assertEqual(f.read(), b"content")

    def test_only_the_last_versions_per_session_are_kept(self):
        import hashlib
        ctx = self.m.Ctx(to_file=False)
        for i in range(self.m.KEEP_PER_SESSION + 2):
            b = f"v{i}".encode()
            self.m.keep_version(ctx, "local_1.json", b, hashlib.sha256(b).hexdigest())
        self.assertEqual(len(os.listdir(os.path.join(self.m.KEPT, "local_1"))), self.m.KEEP_PER_SESSION)

    def test_stale_write_back_keeps_the_rename(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="important rename")
        self.signin(self.C)
        self.round()  # rename reaches B
        self.put(self.C, "local_1", mt=OLD + 2 * 10**9, title="base", lastOpened=1)  # old copy saved again
        self.signin(self.A)
        self.round()
        self.signin(self.C)
        self.round()
        self.assertIn("important rename", self.conflicts())

    def test_unreadable_org_folder_stops_the_round(self):
        parent = os.path.dirname(self.C)
        self.put(self.A, "local_1")
        os.chmod(parent, 0o400)  # can list names, cannot look inside
        try:
            with self.assertRaises(self.m.ScanError):
                self.m.scopes()
        finally:
            os.chmod(parent, 0o700)

    def test_restore_of_an_incomplete_session_does_nothing(self):
        import gzip
        self.put(self.A, "local_1", title="good")
        bad = os.path.join(self.home, "x.json.gz")
        with gzip.open(bad, "wb") as f:
            f.write(json.dumps({"sessionId": "local_1"}).encode())  # no cliSessionId
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run(["/usr/bin/python3", SCRIPT, "--restore", bad, "--force"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.get(self.A, "local_1")["title"], "good")

    def test_restore_updates_the_archive_index(self):
        import gzip
        self.raw(self.B, "archived-sessions.idx", json.dumps({"v": 1, "archived": []}))
        self.put(self.A, "local_1", title="live")
        self.put(self.B, "local_1", title="live")
        old = os.path.join(self.home, "old.json.gz")
        with gzip.open(old, "wb") as f:
            f.write(json.dumps({"sessionId": "local_1", "cliSessionId": "c-local_1", "title": "old",
                                "isArchived": True}).encode())
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run(["/usr/bin/python3", SCRIPT, "--restore", old, "--force"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.B, "archived-sessions.idx")) as f:
            self.assertEqual(json.load(f)["archived"], ["local_1"])
        self.assertIn("live", self.conflicts())  # what the restore replaced is kept

    def test_cleanup_leaves_other_kinds_in_session_folders(self):
        for name in (".state-abcdefgh", ".conflict-abc12345"):
            self.raw(self.B, name, "x", mt=OLD)
        self.m.clean_temp([self.B])
        self.assertEqual(sorted(os.listdir(self.B)), [".conflict-abc12345", ".state-abcdefgh"])

    def test_unreadable_ledger_stops_one_off_runs(self):
        os.makedirs(self.m.DATA, exist_ok=True)
        with open(self.m.STATE, "w") as f:
            f.write("{broken")
        self.put(self.A, "local_1")
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run(["/usr/bin/python3", SCRIPT], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIsNone(self.get(self.B, "local_1"))

    def test_unlistable_account_folder_stops_one_off_runs(self):
        parent = os.path.dirname(self.C)
        self.put(self.A, "local_1")
        os.chmod(parent, 0)
        try:
            env = dict(os.environ, HOME=self.home)
            r = subprocess.run(["/usr/bin/python3", SCRIPT], capture_output=True, text=True, env=env)
        finally:
            os.chmod(parent, 0o700)
        self.assertEqual(r.returncode, 1)
        self.assertIsNone(self.get(self.B, "local_1"))

    def test_absent_archive_flag_keeps_index_entry(self):
        self.raw(self.B, "archived-sessions.idx", json.dumps({"v": 1, "archived": ["local_1"]}))
        self.raw(self.B, "local_1.json", json.dumps({"sessionId": "local_1", "cliSessionId": "x"}))
        self.m.sync_idx(self.B, self.m.Ctx(to_file=False), lambda: True, quiet=False)
        with open(os.path.join(self.B, "archived-sessions.idx")) as f:
            self.assertEqual(json.load(f)["archived"], ["local_1"])


class RoundSeven(Base):
    def run_cli(self, *args):
        env = dict(os.environ, HOME=self.home)
        return subprocess.run(["/usr/bin/python3", SCRIPT, *args], capture_output=True, text=True, env=env)

    def test_restore_puts_a_kept_version_everywhere_and_it_stays(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.put(self.A, "local_1", mt=OLD + 10**9, title="rename")
        self.signin(self.B)
        self.round()
        self.signin(self.C)
        self.round()
        kept = os.path.join(self.m.KEPT, "local_1")
        src = [f for f in sorted(os.listdir(kept))][-1]
        r = self.run_cli("--restore", os.path.join(kept, src), "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for d in (self.A, self.B, self.C):
            self.assertEqual(self.get(d, "local_1")["title"], "base")
        self.led = self.m.load_ledger(self.m.Ctx(to_file=False))
        self.signin(self.A)
        self.round()
        r = self.run_cli("--merge", "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for d in (self.A, self.B, self.C):
            self.assertEqual(self.get(d, "local_1")["title"], "base")
        self.assertIn("rename", self.conflicts())

    def _kept_file(self, title):
        import gzip
        p = os.path.join(self.home, title + ".json.gz")
        with gzip.open(p, "wb") as f:
            f.write(json.dumps({"sessionId": "local_1", "cliSessionId": "c-local_1", "title": title,
                                "isArchived": False}).encode())
        return p

    def test_restore_wins_over_a_pending_edit_and_touches_nothing_else(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD, title="base")
        self.round()
        self.put(self.B, "local_1", mt=time.time_ns() + 3600 * 10**9, title="pending edit")
        self.put(self.A, "local_2", title="unrelated A")
        self.put(self.B, "local_2", mt=OLD + 10**9, title="unrelated B")
        wanted = self._kept_file("wanted")
        r = self.run_cli("--restore", wanted, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for d in (self.A, self.B, self.C):
            self.assertEqual(self.get(d, "local_1")["title"], "wanted")
        self.assertEqual(self.get(self.A, "local_2")["title"], "unrelated A")
        self.assertIsNone(self.get(self.C, "local_2"))
        self.assertIn("pending edit", self.conflicts())
        self.assertTrue(os.path.exists(wanted))

    def test_failed_restore_can_be_retried_with_the_same_file(self):
        import hashlib
        self.put(self.A, "local_1", title="now")
        self.put(self.B, "local_1", title="now")
        ctx = self.m.Ctx(to_file=False)
        for i in range(self.m.KEEP_PER_SESSION):
            b = f"v{i}".encode()
            self.m.keep_version(ctx, "local_1.json", b, hashlib.sha256(b).hexdigest())
        folder = os.path.join(self.m.KEPT, "local_1")
        oldest = os.path.join(folder, sorted(os.listdir(folder))[0])
        import gzip, shutil
        with gzip.open(oldest, "wb") as f:
            f.write(json.dumps({"sessionId": "local_1", "cliSessionId": "c-local_1", "title": "oldest"}).encode())
        os.chmod(self.B, 0o500)
        try:
            r = self.run_cli("--restore", oldest, "--force")
        finally:
            os.chmod(self.B, 0o700)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(os.path.exists(oldest))
        r = self.run_cli("--restore", oldest, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.get(self.B, "local_1")["title"], "oldest")

    def test_restore_leaves_other_index_entries_alone(self):
        self.raw(self.B, "archived-sessions.idx", json.dumps({"v": 1, "archived": []}))
        self.put(self.A, "local_1", title="now")
        self.put(self.B, "local_1", title="now")
        self.put(self.B, "local_9", isArchived=True)  # index out of date for another session
        r = self.run_cli("--restore", self._kept_file("wanted"), "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.B, "archived-sessions.idx")) as f:
            self.assertEqual(json.load(f)["archived"], [])

    def test_ledger_digest_with_trailing_newline_is_unreadable(self):
        os.makedirs(self.m.DATA, exist_ok=True)
        with open(self.m.STATE, "w") as f:
            json.dump({"v": 1, "seen": {}, "latest": {"local_1.json": "a" * 64 + "\n"}}, f)
        with self.assertRaises(self.m.LedgerError):
            self.m.load_ledger(self.m.Ctx(to_file=False))

    def test_unwritable_target_uses_no_kept_slot(self):
        self.put(self.A, "local_1", mt=OLD + 10**9, title="new")
        self.put(self.B, "local_1", mt=OLD, title="old")
        os.chmod(self.B, 0o500)
        try:
            self.round()
        finally:
            os.chmod(self.B, 0o700)
        self.assertEqual(self.conflicts(), [])

    def test_broken_kept_file_restores_nothing(self):
        self.put(self.A, "local_1", title="only copy")
        bad = os.path.join(self.home, "bad.json.gz")
        with open(bad, "wb") as f:
            f.write(b"not gzip")
        r = self.run_cli("--restore", bad, "--force")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.get(self.A, "local_1")["title"], "only copy")

    def test_edit_on_latest_beats_unchanged_latest_after_clock_change(self):
        for d in (self.A, self.B, self.C):
            self.put(d, "local_1", mt=OLD + 5 * 10**9, title="v1")
        self.round()
        self.put(self.B, "local_1", mt=OLD + 3 * 10**9, title="edit on v1")  # clock went back
        self.put(self.C, "local_1", mt=OLD + 2 * 10**9, title="v0 edit")
        self.led["seen"][self.m.rel(self.C) + "/local_1.json"] = "old"  # C had an older copy
        self.signin(self.A)
        self.round()
        self.assertNotEqual(self.get(self.C, "local_1")["title"], "v1")

    def test_merge_fails_when_folders_still_differ(self):
        self.put(self.A, "local_1", mt=OLD, title="a")
        self.put(self.B, "local_1", mt=OLD, title="b")  # same time: left alone
        r = self.run_cli("--merge", "--force")
        self.assertEqual(r.returncode, 1)

    def test_keeping_a_version_again_makes_it_the_newest(self):
        import hashlib
        ctx = self.m.Ctx(to_file=False)
        hs = []
        for i in range(3):
            b = f"v{i}".encode()
            hs.append(hashlib.sha256(b).hexdigest())
            self.m.keep_version(ctx, "local_1.json", b, hs[-1])
        self.m.keep_version(ctx, "local_1.json", b"v0", hs[0])
        names = sorted(os.listdir(os.path.join(self.m.KEPT, "local_1")))
        self.assertEqual(names[-1][7:19], hs[0][:12])
        self.assertEqual(len(names), 3)


class Switching(Base):
    def test_last_edit_before_switch_reaches_the_new_account_later(self):
        # A saves, then the user switches to B before the edit settles.
        self.put(self.A, "local_1", mt=OLD, title="before")
        self.round()
        self.put(self.A, "local_1", mt=time.time_ns(), title="A rename")
        self.signin(self.B)
        self.round()  # A's file still settling: nothing happens
        self.assertEqual(self.get(self.B, "local_1")["title"], "before")
        p = os.path.join(self.A, "local_1.json")
        later = time.time_ns() - 5 * 10**9
        os.utime(p, ns=(later, later))  # settled now
        self.round()
        self.assertEqual(self.get(self.C, "local_1")["title"], "A rename")
        self.assertEqual(self.get(self.B, "local_1")["title"], "before")  # B is signed in: not written
        self.signin(self.C)
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "A rename")

    def test_round_stops_writing_when_account_switches(self):
        for i in range(3):
            self.put(self.A, f"local_{i}")
        all_ = self.m.scopes()
        calls = {"n": 0}

        def allowed(d):
            calls["n"] += 1
            if calls["n"] == 3:
                self.signin(self.B)  # the user switches mid-round
            return d != self.A and self.m.active_scope() == self.A

        self.m.mirror_round(self.m.Ctx(to_file=False), [self.B, self.C], all_, allowed)
        self.assertLessEqual(len(os.listdir(self.B)), 1)

    def test_write_refused_if_target_became_newer(self):
        self.put(self.B, "local_1", mt=OLD + 10**9, title="app save")
        tp = os.path.join(self.B, "local_1.json")
        ok = self.m.write_atomic(tp, b"{}", OLD, lambda: True, self.m._key(os.lstat(tp)))
        self.assertFalse(ok)
        self.assertEqual(self.get(self.B, "local_1")["title"], "app save")
        self.assertEqual([n for n in os.listdir(self.B) if n.startswith(".mirror-")], [])

    def test_write_refused_if_folder_became_signed_in(self):
        ok = self.m.write_atomic(os.path.join(self.B, "local_1.json"), b"{}", OLD, lambda: False)
        self.assertFalse(ok)
        self.assertEqual(os.listdir(self.B), [])


class Archive(Base):
    def idx(self, d, ids, **extra):
        body = {"v": 1, "archived": ids}
        body.update(extra)
        self.raw(d, "archived-sessions.idx", json.dumps(body))

    def read_idx(self, d):
        with open(os.path.join(d, "archived-sessions.idx")) as f:
            return json.load(f)

    def test_archive_follows_and_index_matches(self):
        self.idx(self.B, ["local_stale"], keep="me")
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertTrue(self.get(self.B, "local_1")["isArchived"])
        # entries whose file is not there are kept: the tool only changes what it can read
        self.assertEqual(self.read_idx(self.B), {"v": 1, "archived": ["local_1", "local_stale"], "keep": "me"})

    def test_unarchive_removes_entry(self):
        self.idx(self.B, ["local_1"])
        self.put(self.B, "local_1", mt=OLD, isArchived=True)
        self.put(self.A, "local_1", mt=OLD + 10**9, isArchived=False)
        self.round()
        self.assertEqual(self.read_idx(self.B)["archived"], [])

    def test_unlistable_folder_keeps_its_index(self):
        self.idx(self.B, ["local_1"])
        self.put(self.B, "local_1", isArchived=True)
        os.chmod(self.B, 0o300)  # writable, not listable
        try:
            self.round()
        finally:
            os.chmod(self.B, 0o700)
        self.assertEqual(self.read_idx(self.B)["archived"], ["local_1"])

    def test_unreadable_session_keeps_its_entry(self):
        self.idx(self.B, ["local_1"])
        p = self.put(self.B, "local_1", isArchived=True)
        os.chmod(p, 0)
        try:
            self.round()
        finally:
            os.chmod(p, 0o600)
        self.assertEqual(self.read_idx(self.B)["archived"], ["local_1"])

    def test_index_changed_meanwhile_is_not_replaced(self):
        self.idx(self.B, [])
        self.put(self.B, "local_1", isArchived=True)
        real_replace = self.m.os.replace

        def app_saves_first(src, dst):
            if dst.endswith("archived-sessions.idx"):
                raise AssertionError("should not be reached")
            return real_replace(src, dst)

        real_lstat = self.m.os.lstat
        n = {"i": 0}

        def lstat(path, *a, **k):
            if str(path).endswith("archived-sessions.idx"):
                n["i"] += 1
                if n["i"] == 2:  # second look, right before replacing: the app saved meanwhile
                    self.idx(self.B, ["local_app"], revision=2)
                    later = OLD + 5 * 10**9
                    os.utime(os.path.join(self.B, "archived-sessions.idx"), ns=(later, later))
            return real_lstat(path, *a, **k)

        self.m.os.lstat, self.m.os.replace = lstat, app_saves_first
        try:
            self.m.sync_idx(self.B, self.m.Ctx(to_file=False), lambda: True)
        finally:
            self.m.os.lstat, self.m.os.replace = real_lstat, real_replace
        self.assertEqual(self.read_idx(self.B), {"v": 1, "archived": ["local_app"], "revision": 2})

    def test_dry_run_reports_index_changes(self):
        self.idx(self.B, [])
        self.put(self.B, "local_1", isArchived=True)
        self.assertTrue(self.m.sync_idx(self.B, self.m.Ctx(dry=True, to_file=False), lambda: True))
        self.assertEqual(self.read_idx(self.B)["archived"], [])

    def test_signed_in_index_is_never_written(self):
        self.idx(self.A, ["local_stale"])
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertEqual(self.read_idx(self.A)["archived"], ["local_stale"])

    def test_index_repaired_on_a_later_quiet_round(self):
        self.idx(self.B, [])
        self.put(self.B, "local_1", isArchived=True)
        self.put(self.B, "local_2", mt=time.time_ns())  # unrelated file still settling
        self.round()
        self.assertEqual(self.read_idx(self.B)["archived"], [])
        p = os.path.join(self.B, "local_2.json")
        os.utime(p, ns=(OLD, OLD))
        self.round()
        self.assertEqual(self.read_idx(self.B)["archived"], ["local_1"])

    def test_entry_for_unreadable_file_is_kept(self):
        self.idx(self.B, ["local_odd"])
        self.raw(self.B, "local_odd.json", "not json")
        self.round()
        self.assertEqual(self.read_idx(self.B)["archived"], ["local_odd"])

    def test_index_of_unknown_shape_is_left_alone(self):
        self.raw(self.B, "archived-sessions.idx", json.dumps({"archived": [{"id": 1}]}))
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertIsNotNone(self.get(self.B, "local_1"))
        self.assertEqual(self.read_idx(self.B), {"archived": [{"id": 1}]})

    def test_missing_index_left_missing(self):
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertFalse(os.path.exists(os.path.join(self.B, "archived-sessions.idx")))


class Cli(Base):
    def run_cli(self, *args):
        env = dict(os.environ, HOME=self.home)
        return subprocess.run(["/usr/bin/python3", SCRIPT, *args], capture_output=True, text=True, env=env)

    def test_loop_with_dry_run_or_small_interval_is_refused(self):
        for args in (["--loop", "5", "--dry-run"], ["--loop", "0"], ["--loop", "-1"]):
            r = self.run_cli(*args)
            self.assertNotEqual(r.returncode, 0, args)

    def test_bad_config_status_says_unknown_and_fails(self):
        self.raw(self.app, "config.json", "[1]")
        r = self.run_cli("--status")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("unknown", r.stdout)

    def test_merge_brings_every_folder_to_the_newest(self):
        self.put(self.B, "local_1", mt=OLD, title="b")
        self.put(self.C, "local_1", mt=OLD + 10**9, title="c")
        self.put(self.C, "local_2", mt=time.time_ns(), title="just written")  # merge does not wait
        r = self.run_cli("--merge", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        for d in (self.A, self.B):
            self.assertEqual(self.get(d, "local_1")["title"], "c")
            self.assertEqual(self.get(d, "local_2")["title"], "just written")

    def test_status_writes_nothing(self):
        self.put(self.A, "local_1")
        r = self.run_cli("--status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(self.B), [])
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library", "Application Support", "claude-session-mirror")))

    def test_status_does_not_offer_fresh_files(self):
        self.put(self.A, "local_1", mt=time.time_ns())
        r = self.run_cli("--status")
        self.assertIn("nothing", r.stdout)

    def test_log_is_private(self):
        self.put(self.A, "local_1")
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        log = os.path.join(self.home, "Library", "Application Support", "claude-session-mirror", "mirror.log")
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
