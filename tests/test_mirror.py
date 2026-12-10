"""Tests for claude_session_mirror. Run: /usr/bin/python3 -m unittest discover -s tests

Every test builds a fake HOME in a temp directory. Nothing touches the real ~/Library.
"""
import importlib, json, os, shutil, subprocess, sys, tempfile, time, unittest, uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "claude_session_mirror.py")
OLD = time.time_ns() - 60 * 10**9  # a "settled" modification time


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
        self.A = self.scope()
        self.B = self.scope()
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
        data = {"sessionId": sid, "cliSessionId": U(), "title": "t", "isArchived": False}
        data.update(fields)
        p = os.path.join(d, sid + ".json")
        with open(p, "w") as f:
            json.dump(data, f)
        os.utime(p, ns=(mt, mt))
        return p

    def get(self, d, sid):
        p = os.path.join(d, sid + ".json")
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return json.load(f)

    def round(self, src=None, dry=False):
        ctx = self.m.Ctx(dry=dry, to_file=False)
        return self.m.mirror_round(ctx, src or self.A), ctx


class Copying(Base):
    def test_copies_missing_and_keeps_time_and_mode(self):
        p = self.put(self.A, "local_1", title="one")
        self.round()
        q = os.path.join(self.B, "local_1.json")
        self.assertEqual(open(p, "rb").read(), open(q, "rb").read())
        self.assertEqual(os.stat(p).st_mtime_ns, os.stat(q).st_mtime_ns)
        self.assertEqual(os.stat(q).st_mode & 0o777, 0o600)

    def test_newer_target_is_kept(self):
        self.put(self.A, "local_1", mt=OLD, title="old")
        self.put(self.B, "local_1", mt=OLD + 10**9, title="new")
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "new")

    def test_older_target_is_replaced(self):
        self.put(self.A, "local_1", mt=OLD + 10**9, title="new")
        self.put(self.B, "local_1", mt=OLD, title="old")
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "new")

    def test_same_time_different_content_is_a_conflict_left_alone(self):
        self.put(self.A, "local_1", title="aaaa")
        self.put(self.B, "local_1", title="b")
        self.round()
        self.assertEqual(self.get(self.B, "local_1")["title"], "b")

    def test_recently_written_source_waits(self):
        self.put(self.A, "local_1", mt=time.time_ns())
        self.round()
        self.assertIsNone(self.get(self.B, "local_1"))

    def test_invalid_files_are_skipped_and_others_still_copy(self):
        for name, body in [("local_bad1", "{\"title\":"), ("local_bad2", "[1,2]"), ("local_bad3", "{\"sessionId\":\"other\",\"cliSessionId\":\"x\"}")]:
            p = os.path.join(self.A, name + ".json")
            open(p, "w").write(body)
            os.utime(p, ns=(OLD, OLD))
        self.put(self.A, "local_good")
        self.round()
        self.assertEqual(sorted(os.listdir(self.B)), ["local_good.json"])

    def test_other_files_and_non_uuid_dirs_untouched(self):
        open(os.path.join(self.A, "scheduled-tasks.json"), "w").write("{}")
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
        self.round(dry=True)
        self.assertEqual(os.listdir(self.B), [])
        self.assertFalse(os.path.exists(self.m.DATA))

    def test_three_accounts(self):
        C = self.scope()
        self.put(self.A, "local_1")
        self.round()
        self.assertIsNotNone(self.get(C, "local_1"))


class Races(Base):
    def test_round_stops_when_account_switches(self):
        for i in range(3):
            self.put(self.A, f"local_{i}")
        calls = {"n": 0}

        def still():
            calls["n"] += 1
            return calls["n"] <= 1

        self.m.copy_newer(self.A, [self.B], self.m.Ctx(to_file=False), still_source=still)
        self.assertEqual(len(os.listdir(self.B)), 1)

    def test_write_refused_if_target_became_newer(self):
        self.put(self.B, "local_1", mt=OLD + 10**9, title="app save")
        ok = self.m.write_atomic(os.path.join(self.B, "local_1.json"), b"{}", OLD, self.m.Ctx(to_file=False))
        self.assertFalse(ok)
        self.assertEqual(self.get(self.B, "local_1")["title"], "app save")
        self.assertEqual([n for n in os.listdir(self.B) if n.startswith(".mirror-")], [])

    def test_file_changing_while_read_is_skipped(self):
        p = self.put(self.A, "local_1")
        real_stat, n = os.stat, {"i": 0}

        def flaky_stat(path, *a, **k):
            st = real_stat(path, *a, **k)
            if path == p:
                n["i"] += 1
                if n["i"] == 2:  # second stat inside read_session: pretend it grew
                    with open(p, "a") as f:
                        f.write(" ")
                    os.utime(p, ns=(OLD + 5, OLD + 5))
                    return real_stat(path, *a, **k)
            return st

        self.m.os.stat = flaky_stat
        try:
            r = self.m.read_session(p)
        finally:
            self.m.os.stat = real_stat
        self.assertEqual(r, "changing")


class Archive(Base):
    def idx(self, d, ids):
        open(os.path.join(d, "archived-sessions.idx"), "w").write(json.dumps({"v": 1, "archived": ids}))

    def read_idx(self, d):
        return json.load(open(os.path.join(d, "archived-sessions.idx")))

    def test_archive_follows_and_index_matches(self):
        self.idx(self.B, ["local_stale"])
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertTrue(self.get(self.B, "local_1")["isArchived"])
        self.assertEqual(self.read_idx(self.B), {"v": 1, "archived": ["local_1"]})

    def test_missing_index_left_missing(self):
        self.put(self.A, "local_1", isArchived=True)
        self.round()
        self.assertFalse(os.path.exists(os.path.join(self.B, "archived-sessions.idx")))


class Cli(Base):
    def run_cli(self, *args):
        env = dict(os.environ, HOME=self.home)
        return subprocess.run(["/usr/bin/python3", SCRIPT, *args], capture_output=True, text=True, env=env)

    def test_loop_with_dry_run_is_refused(self):
        r = self.run_cli("--loop", "5", "--dry-run")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot be combined", r.stderr)

    def test_bad_config_does_not_crash(self):
        open(os.path.join(self.app, "config.json"), "w").write("[1]")
        r = self.run_cli("--status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("unknown", r.stdout)

    def test_merge_pulls_newest_into_signed_in_account(self):
        C = self.scope()
        self.put(self.B, "local_1", mt=OLD, title="b")
        self.put(C, "local_1", mt=OLD + 10**9, title="c")
        r = self.run_cli("--merge", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.get(self.A, "local_1")["title"], "c")

    def test_status_writes_nothing(self):
        self.put(self.A, "local_1")
        self.run_cli("--status")
        self.assertEqual(os.listdir(self.B), [])
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library", "Application Support", "claude-session-mirror")))


if __name__ == "__main__":
    unittest.main()
