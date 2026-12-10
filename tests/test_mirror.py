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
        return self.m.mirror_round(ctx, [d for d in all_ if d != act], all_, self.m.others_allowed(act))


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
        ok = self.m.write_atomic(os.path.join(self.B, "local_1.json"), b"{}", OLD, lambda: True)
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
        self.assertEqual(self.read_idx(self.B), {"v": 1, "archived": ["local_1"], "keep": "me"})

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

    def test_log_is_private(self):
        self.put(self.A, "local_1")
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        log = os.path.join(self.home, "Library", "Application Support", "claude-session-mirror", "mirror.log")
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
