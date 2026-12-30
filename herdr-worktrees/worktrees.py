"""Remove finished git worktrees and their Docker stacks.

`sweep` removes a worktree only when its PR is merged at the worktree's exact
HEAD, it is clean, and nothing is using it. `discard` removes the focused
pane's worktree whatever its state, after a confirmation.
"""
import fcntl
import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "herdr-app-parity"))
import parity  # noqa: E402

ROOTS = [os.path.expanduser(r) for r in ("~/Documents/REPOS", "~/Documents/RTM_REPOS", "~/REPOS")]
# claude-code-config's record-worktree.py hook writes panes/<pane id> here.
STATE = os.path.expanduser("~/.local/state/herdr/plugins/herdr-worktrees")
PANES = os.path.join(STATE, "panes")
PROJECT = "com.docker.compose.project"
WORKTREE = "com.clippd.worktree"  # set by the Makefiles on image build; containers inherit it


def run(*cmd):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        return subprocess.run(cmd, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found")


def lines(*cmd):
    return run(*cmd).stdout.splitlines()


def worktree_of(path):
    m = re.match(r"(.+?/\.worktrees/[^/]+)", path or "")
    return m and m[1]


def inside(path, parent):
    return path == parent or path.startswith(parent + "/")


def recorded(pane_id):
    try:
        with open(os.path.join(PANES, pane_id)) as f:
            return f.read().strip()
    except OSError:
        return None


def pane_worktree(pane):
    return recorded(pane["pane_id"]) or worktree_of(pane.get("foreground_cwd")) or worktree_of(pane.get("cwd"))


def in_use(panes):
    paths = {p.get(k) for p in panes for k in ("cwd", "foreground_cwd")} | {recorded(p["pane_id"]) for p in panes}
    paths |= {line[1:] for line in lines("lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fn") if line[0] == "n"}
    return {w for w in map(worktree_of, paths) if w}


def forget_closed(panes):
    live = {p["pane_id"] for p in panes}
    for f in glob.glob(os.path.join(PANES, "*")):
        if os.path.basename(f) not in live:
            os.remove(f)


def worktrees():
    """Every linked worktree under a repo's .worktrees/, as {path, repo, head, branch}."""
    repos = {d.split("/.worktrees/")[0] for r in ROOTS for depth in ("*", "*/*") for d in glob.glob(f"{r}/{depth}/.worktrees/*")}
    found = []
    for repo in sorted(repos):
        for block in run("git", "-C", repo, "worktree", "list", "--porcelain").stdout.split("\n\n"):
            wt = dict(line.partition(" ")[::2] for line in block.splitlines())
            if wt.get("worktree", "").startswith(repo + "/.worktrees/") and os.path.isdir(wt["worktree"]):
                found.append({"path": wt["worktree"], "repo": repo, "head": wt["HEAD"],
                              "branch": wt.get("branch", "").removeprefix("refs/heads/")})
    return found


def dirty(path):
    """Uncommitted files. A failed git status counts as dirty, so it never leads to a removal."""
    out = run("git", "-C", path, "status", "--porcelain")
    return out.stdout.splitlines() if out.returncode == 0 else ["?? git status failed"]


def pull_requests(wt):
    if not wt["branch"]:
        return []
    out = subprocess.run(["gh", "pr", "list", "--head", wt["branch"], "--state", "all", "--json", "number,state,headRefOid"],
                         cwd=wt["path"], capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 else []


def merged(wt, prs):
    states = {pr["state"] for pr in prs}
    return "OPEN" not in states and any(pr["state"] == "MERGED" and pr["headRefOid"] == wt["head"] for pr in prs)


def classify(used):
    """Split the merged worktrees into removable and dirty."""
    idle = [wt for wt in worktrees() if wt["path"] not in used and wt["branch"] not in ("", "main", "master")]
    with ThreadPoolExecutor(8) as pool:
        done = [wt for wt, prs in zip(idle, pool.map(pull_requests, idle)) if merged(wt, prs)]
        changes = list(pool.map(lambda wt: dirty(wt["path"]), done))
    return [wt for wt, c in zip(done, changes) if not c], [wt for wt, c in zip(done, changes) if c]


def containers():
    """(id, name, compose project, worktree folder) for every container. The last two are empty when unknown."""
    labels = [f'{{{{.Label "{label}"}}}}' for label in (PROJECT, f"{PROJECT}.working_dir", WORKTREE)]
    rows = [line.split("\t") for line in lines("docker", "ps", "-a", "--format", "\t".join(["{{.ID}}", "{{.Names}}", *labels]))]
    return [(i, name, project, wd or wt) for i, name, project, wd, wt in rows]


def images():
    """(name:tag, worktree folder) for every image labelled with the worktree it was built in."""
    ids = sorted(set(lines("docker", "image", "ls", "-q", "--filter", f"label={WORKTREE}")))
    if not ids:
        return []
    fmt = f'{{{{range .RepoTags}}}}{{{{.}}}}\t{{{{index $.Config.Labels "{WORKTREE}"}}}}{{{{println}}}}{{{{end}}}}'
    return [tuple(line.split("\t")) for line in lines("docker", "image", "inspect", "--format", fmt, *ids) if line]


def owns(path, container):
    """Unlabelled `docker run` containers are matched by name, which our Makefiles take from the folder."""
    _, name, _, folder = container
    return inside(folder, path) if folder else name.replace("_", "-") == os.path.basename(path).replace("_", "-")


def orphans():
    paths = {worktree_of(row[-1]) for row in containers() + images()} - {None}
    return sorted(p for p in paths if any(inside(p, r) for r in ROOTS) and not os.path.exists(p))


def take_down(path):
    """Remove the containers started from path, their networks and volumes, and the images built there."""
    rows = containers()
    mine = [row for row in rows if owns(path, row)]
    if mine:
        run("docker", "rm", "-f", "-v", *(row[0] for row in mine))
    for project in {row[2] for row in mine} - {row[2] for row in rows if row not in mine} - {""}:
        label = f"label={PROJECT}={project}"
        # A volume with an explicit name may be shared between worktrees, so take only the project-prefixed ones.
        volumes = [v for v in lines("docker", "volume", "ls", "-q", "--filter", label) if v.startswith(project + "_")]
        for kind, found in (("volume", volumes), ("network", lines("docker", "network", "ls", "-q", "--filter", label))):
            for name in found:
                run("docker", kind, "rm", name)
    for _, name, project, _ in mine:
        if not project:
            run("docker", "volume", "rm", name)  # the Dagster repos name their volume after the container
    for tag, folder in images():
        if inside(folder, path):
            run("docker", "image", "rm", tag)


def remove(wt, force=False):
    """Returns git's error, or an empty string once the worktree is gone."""
    take_down(wt["path"])
    out = run("git", "-C", wt["repo"], "worktree", "remove", *(["--force"] if force else []), wt["path"])
    if out.returncode:
        return out.stderr.strip()
    if wt["branch"]:
        run("git", "-C", wt["repo"], "branch", "-D", wt["branch"])
    print(f"removed {wt['path']} ({wt['branch'] or 'detached'} at {wt['head']})")
    return ""


def notify(title, body):
    run(parity.HERDR, "notification", "show", title, "--body", body)


def names(wts):
    return ", ".join(os.path.basename(wt["path"]) for wt in wts)


@contextmanager
def lock(wait):
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "lock"), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            sys.exit(0)  # another sweep is running
        yield


def report_dirty(kept):
    """Notify about merged worktrees with uncommitted files, only when the list changes."""
    seen, now = os.path.join(STATE, "dirty"), "\n".join(sorted(wt["path"] for wt in kept))
    try:
        with open(seen) as f:
            if f.read() == now:
                return
    except OSError:
        pass
    os.makedirs(STATE, exist_ok=True)
    with open(seen, "w") as f:
        f.write(now)
    if kept:
        notify(f"{len(kept)} merged worktrees have uncommitted files", names(kept))


def sweep(dry_run):
    panes = parity.snapshot()["panes"]  # fails when herdr is down, before anything is removed
    ready, kept = classify(in_use(panes))
    if dry_run:
        for title, paths in (("Would remove", [wt["path"] for wt in ready]),
                             ("Would clean up Docker for missing worktrees", orphans()),
                             ("Keeping, merged but has uncommitted files", [wt["path"] for wt in kept])):
            print(f"{title} ({len(paths)}):", *paths, sep="\n  ")
        return
    forget_closed(panes)
    gone, failed = [], []
    for wt in ready:
        error = remove(wt)
        (failed if error else gone).append(wt)
        if error:
            print(f"kept {wt['path']}: {error}")
    for path in orphans():
        take_down(path)
    run("docker", "builder", "prune", "-f", "--filter", "until=168h")
    if gone:
        notify(f"Removed {len(gone)} merged worktrees", names(gone))
    if failed:
        notify(f"Could not remove {len(failed)} merged worktrees", names(failed))
    report_dirty(kept)


def discard():
    pane = parity.focused(parity.snapshot())
    path = pane and pane_worktree(pane)
    wt = next((w for w in worktrees() if w["path"] == path), None)
    if not wt:
        input("No worktree is recorded for this pane. Press enter to close.")
        return
    prs, changes = pull_requests(wt), dirty(path)
    unpushed = [] if merged(wt, prs) else lines("git", "-C", path, "log", "--oneline", "HEAD", "--not", "--remotes")
    print(f"Discard {path}\n  branch  {wt['branch'] or 'detached'}")
    for pr in prs:
        print(f"  PR      #{pr['number']} {pr['state'].lower()}" + (" (stays open)" if pr["state"] == "OPEN" else ""))
    print(f"  docker  {', '.join(row[1] for row in containers() if owns(path, row)) or 'no containers'} (volumes are deleted too)")
    others = [p["pane_id"] for p in parity.snapshot()["panes"] if p["pane_id"] != pane["pane_id"] and pane_worktree(p) == path]
    if others:
        print(f"  also open in {', '.join(others)}")
    for title, items in (("Uncommitted files", changes), ("Commits not on any remote", unpushed)):
        if items:
            print(f"\n{title} ({len(items)}), lost for good:", *items[:10], sep="\n  ")
    word = "discard" if changes or unpushed else "y"
    if input(f"\nType {word} to delete it and close the pane, anything else to cancel: ").strip().lower() != word:
        return
    print("Removing...")
    with lock(wait=True):
        run(parity.HERDR, "pane", "close", pane["pane_id"])
        parity.even(pane["tab_id"])
        error = remove(wt, force=True)
    if error:
        input(f"{error}\nPress enter to close.")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "sweep":
        with lock(wait=False):
            sweep("--dry-run" in sys.argv)
    elif cmd == "open-discard":
        run(parity.HERDR, "plugin", "pane", "open", "--plugin", "herdr-worktrees", "--entrypoint", "discard")
    elif cmd == "discard":
        discard()
