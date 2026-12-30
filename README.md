# herdr-config

My herdr setup: the herdr-app desktop config (Windows, driving WSL) and the terminal herdr plugins.

| Path | What it is |
| --- | --- |
| `app/` | herdr-app config: `keys.json`, `settings.json`, the `mine` layout, the `grey` and `rm-dev` themes, and mods. |
| `core/config.toml` | herdr-core config: terminals start in WSL Ubuntu. |
| `shell/herdr.zsh` | Sourced from `~/.zshrc`: labels each herdr terminal with its WSL folder. |
| `herdr-blocked/`, `herdr-app-parity/`, `herdr-worktrees/`, `config.toml` | Terminal herdr plugins and config, with the same ctrl-a keys as herdr-app. |

herdr-app mods:

| Mod | What it does |
| --- | --- |
| `prefix` | `ctrl-a` prefix menu: rename agent, block/unblock, Cursor, split/even/zoom, themes. |
| `agents-named` | Sidebar agents list: agent name over space name, grouped by space, blocked agents in their own group, zoom lock. |
| `pane-z` | Pane header: agent name, WSL path, zoom badge. |
| `tabs-bar` | Top bar: tab pills only when a space has more than one tab. |
| `chrome-rm` | Sidebar header with the rhodrimorgan.dev logo. |
| `spaces-rm`, `menu-rm` | Spaces list and right-click menu; Close on a space or tab skips the confirm. |

| Plugin | What it does |
| --- | --- |
| `herdr-blocked` | Parks the focused pane in a `⛔ blocked` tab and tags it in the agents list. |
| `herdr-app-parity` | herdr-app's menu actions herdr lacks: split and close (widths evened after), even out panes, flip panes between side by side and stacked, open in Cursor, switch theme. |
| `herdr-worktrees` | Removes finished worktrees when a pane closes, and discards abandoned ones on demand. |

Keybindings and actions: [COMMANDS.md](COMMANDS.md).

## Install

```sh
make install      # everything below (safe to re-run)
make install-app  # copy app/ and core/ into the Windows profile
make link         # link plugins only
make config       # install config only
make uninstall    # unlink plugins
make list         # show installed plugins
make test         # run the plugin tests
make sweep-dry-run  # list the worktrees the next sweep would remove
```

Plugins are linked, not copied, so edits here take effect on the next action run.

## Worktree cleanup

`herdr-worktrees` sweeps the `.worktrees/` of every repo under `~/Documents/REPOS`, `~/Documents/RTM_REPOS` and `~/REPOS` when a pane, tab or workspace closes. It removes a worktree, its branch and its Docker containers, volumes and images, only when all of these hold:

- its PR is merged, and the PR's last commit is the worktree's HEAD
- it has no uncommitted files (gitignored files don't count, and are deleted with it)
- no open pane last worked in it, and no process is running in it

Merged worktrees with uncommitted files are kept and listed in a notification. The sweep also cleans up Docker for worktrees that are already gone, and prunes Docker build cache older than a week.

Containers are matched by compose folder, by the `com.clippd.worktree` image label, or by a name equal to the worktree folder's. Images are matched by the label only.

Herdr can't see which worktree Claude moved into, so the `record-worktree.py` hook in [claude-code-config](https://github.com/Rhodri-Morgan/claude-code-config) records it per pane. Install that first: without it, open panes don't protect their worktree.

## Config

This repo owns herdr's `~/.config/herdr/config.toml`. `make config` builds it from `config.toml`, every plugin's `keys.toml` and the `THEME` file in `herdr-app-parity/themes/`, backs up the old file if it changed, and reloads herdr. Edit those files here, not the live config, which is overwritten on install.

## herdr-app

`make install-app` copies `app/` over `%USERPROFILE%\.config\herdr-app` and `core/config.toml` to `%APPDATA%\herdr-core`. They're copied, not linked, because Windows can't follow WSL symlinks, so edit here and re-run it.

Agents' WSL folders reach herdr-app through an `hc` label. Run `setx WSLENV HC_TERMINAL_ID` once in Windows and add `source ~/REPOS/herdr-config/shell/herdr.zsh` to `~/.zshrc`.

## Requirements

- herdr 0.9.0+
- `python3` for the plugins
- `gh`, logged in, for `herdr-worktrees`
