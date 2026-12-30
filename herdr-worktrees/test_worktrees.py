import os
import subprocess
import tempfile
import unittest
from unittest import mock

import worktrees as w


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


class Sweep(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.realpath(tmp.name)
        self.repo = f"{root}/repo"
        git(root, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")
        self.prs = {}
        real_run = w.run
        for target, new in (("ROOTS", [root]), ("STATE", f"{root}/state"), ("PANES", f"{root}/state/panes"),
                            ("containers", lambda: []), ("images", lambda: []), ("notify", mock.Mock()),
                            ("run", lambda *cmd: subprocess.CompletedProcess(cmd, 0, "", "") if cmd[0] == "docker" else real_run(*cmd)),
                            ("pull_requests", lambda wt: self.prs.get(wt["branch"], []))):
            patch = mock.patch.object(w, target, new)
            patch.start()
            self.addCleanup(patch.stop)

    def add(self, name, state="MERGED", oid=None):
        path = f"{self.repo}/.worktrees/{name}"
        git(self.repo, "worktree", "add", "-q", "-b", name, path)
        head = w.lines("git", "-C", path, "rev-parse", "HEAD")[0]
        self.prs[name] = [{"number": 1, "state": state, "headRefOid": oid or head}]
        return path

    def sweep(self, panes=()):
        with mock.patch.object(w.parity, "snapshot", lambda: {"panes": list(panes)}), \
                mock.patch.object(w, "orphans", lambda: []), mock.patch("builtins.print"):
            w.sweep(False)

    def test_removes_only_finished_worktrees(self):
        done, still_open = self.add("done"), self.add("open", "OPEN")
        ahead, changed = self.add("ahead", oid="0" * 40), self.add("changed")
        closed, no_pr = self.add("closed", "CLOSED"), self.add("no-pr")
        self.prs["no-pr"] = []
        open(f"{changed}/new.txt", "w").close()
        self.sweep()
        self.assertFalse(os.path.exists(done))
        self.assertEqual(w.lines("git", "-C", self.repo, "branch", "--list", "done"), [])
        for path in (still_open, ahead, changed, closed, no_pr):
            self.assertTrue(os.path.exists(path), path)

    def test_keeps_worktree_until_its_pane_closes(self):
        path = self.add("done")
        os.makedirs(w.PANES)
        with open(f"{w.PANES}/w1:p1", "w") as f:
            f.write(path)
        self.sweep([{"pane_id": "w1:p1", "cwd": self.repo}])
        self.assertTrue(os.path.exists(path))
        self.sweep()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(os.listdir(w.PANES), [])

    def test_keeps_worktree_a_process_runs_in(self):
        path = self.add("done")
        proc = subprocess.Popen(["sleep", "30"], cwd=path)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.sweep()
        self.assertTrue(os.path.exists(path))

    def test_reopened_pr_is_not_merged(self):
        prs = [{"state": "MERGED", "headRefOid": "a"}, {"state": "OPEN", "headRefOid": "a"}]
        self.assertFalse(w.merged({"head": "a"}, prs))


class Docker(unittest.TestCase):
    def take_down(self, path, rows, images=()):
        calls = []

        def lines(*cmd):
            return ["mine_pgdata", "shared-cache"] if cmd[1] == "volume" else []

        with mock.patch.object(w, "containers", lambda: rows), mock.patch.object(w, "lines", lines), \
                mock.patch.object(w, "images", lambda: images), mock.patch.object(w, "run", lambda *cmd: calls.append(cmd[1:])):
            w.take_down(path)
        return calls

    def test_takes_down_only_the_worktrees_own_stack(self):
        rows = [("1", "mine-db-1", "mine", "/r/.worktrees/a"), ("2", "other-db-1", "other", "/r/.worktrees/ab")]
        images = [("local/x:a", "/r/.worktrees/a"), ("local/x:ab", "/r/.worktrees/ab")]
        self.assertEqual(self.take_down("/r/.worktrees/a", rows, images),
                         [("rm", "-f", "-v", "1"), ("volume", "rm", "mine_pgdata"), ("image", "rm", "local/x:a")])

    def test_takes_down_plain_containers_by_label_or_name(self):
        rows = [("1", "anything", "", "/r/.worktrees/my-tree"), ("2", "my_tree", "", ""), ("3", "my_tree_2", "", "")]
        self.assertEqual(self.take_down("/r/.worktrees/my-tree", rows),
                         [("rm", "-f", "-v", "1", "2"), ("volume", "rm", "anything"), ("volume", "rm", "my_tree")])


if __name__ == "__main__":
    unittest.main()
