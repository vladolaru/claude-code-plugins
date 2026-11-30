# Running the unreleased plugin against a real repository

Read this before exercising plugin changes end to end, and before trusting a review that a dev session produced.

There is one wrapper per host. They reach the same end by different means, because Codex cannot load a plugin from a folder; [Codex](#codex) below covers its wrapper. The rest of this page up to that section is about Claude Code.

Start Claude Code through the wrapper at the repository root:

```bash
scripts/claude-pirategoat-tools-dev                          # interactive
scripts/claude-pirategoat-tools-dev -p "review this branch"  # headless; args pass through
```

Symlink it onto your `PATH` if you want it everywhere; it resolves the worktree from its own location, following symlinks.

## What it does

Two flags that always travel together:

```bash
claude --plugin-dir <worktree>/plugins/pirategoat-tools \
       --settings '{"enabledPlugins":{"pirategoat-tools@<marketplace>":false}}'
```

`--plugin-dir` loads the worktree in place, so edits apply to the next session with no sync step. The `--settings` override is not optional: `--plugin-dir` alone loads the worktree alongside the installed release, and both register the same commands and agents. The release's plugin id is derived from `.claude-plugin/marketplace.json`, so renaming the marketplace cannot leave the wrapper disabling a plugin that no longer exists.

Nothing is installed, cached, or written to disk. `claude plugin list` reports the worktree copy as `pirategoat-tools@inline` with `Status: loaded`; the release keeps its own entry, disabled only inside that process. A plain `claude` is always the released version, so forgetting the wrapper puts you on the safe version.

The wrapper passes `--dangerously-skip-permissions`, because these sessions exist to exercise the pipeline end to end. It is scoped to the wrapper rather than aliased onto `claude`, so ordinary sessions keep their prompts. The remaining backstop is the `yoloing-safe` PreToolUse hook; check it is enabled with `claude plugin list | grep -A3 yoloing-safe`.

## Which version and which build ran

`plugin_version` in the run manifest records the worktree version (`_detect_plugin_version()` falls back to the CHANGELOG's top version when the plugin root's directory name is not a semver), even though `claude plugin list` shows `Version: unknown` for an inline load:

```bash
python3 scripts/analysis/review_run_metrics.py --last 1 --format json | grep plugin_version
```

`plugin_version` only moves at a release, so every dev-mount commit between two releases stamps the same number. `_detect_plugin_commit()` records the checkout's short HEAD as `plugin_commit` in `run-config.json`, the one artifact that could not otherwise answer the question. It resolves for ordinary installs too (a marketplace install is a clone) and is `null` only where there is no repository to ask:

```bash
python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["plugin_commit"])' <run dir>/run-config.json
```

## Caveats

- The mount is the live working tree, uncommitted edits included. Check `git status` before starting a session you intend to trust.
- Edits made during a session do not affect the already-loaded plugin; restart the wrapper.
- The PreToolUse hook records `$CLAUDE_PLUGIN_ROOT` in `~/.pirategoat-tools/sessions/<session id>/plugin-root` before every Bash call, which under the wrapper is the checkout; a release session open at the same time writes its own file, so the two never mix.

## Codex

```bash
scripts/codex-pirategoat-tools-dev                       # interactive
scripts/codex-pirategoat-tools-dev exec "review this branch"   # headless; args pass through
scripts/codex-pirategoat-tools-dev --clean               # remove what the wrapper left in the Codex home
```

Symlink it onto your `PATH` the same way as the Claude wrapper; it resolves the worktree from its own location, following symlinks.

### What the Codex wrapper does

Codex loads a plugin only from its own cache, `$CODEX_HOME/plugins/cache/<marketplace>/<plugin>/<version>/`, and only when a config file names it. A `-c` override neither enables nor disables a plugin; a config profile does both. So the wrapper:

1. Copies the working tree's `plugins/pirategoat-tools/` into the cache under its own marketplace name, `<marketplace>-dev`, replacing whatever an earlier run left there. A released install lives under `<marketplace>` and is not touched.
2. Writes `$CODEX_HOME/pirategoat-tools-dev.config.toml`, a profile that enables the copy and disables the release.
3. Starts `codex --profile pirategoat-tools-dev --no-daemon --dangerously-bypass-approvals-and-sandbox` with your arguments after it.

`config.toml` is never written. Without the profile no config names the copy, so Codex does not count it as installed, and a plain `codex` is the released version or no pirategoat-tools at all. The profile sits on top of your `config.toml`, so the session keeps your model, MCP servers, hooks and instructions.

`--no-daemon` is part of the mechanism: without it the terminal UI can attach to a shared background server that was started without the profile.

The wrapper refuses to start when the generated Codex files are stale, because Codex loads the adapters under `codex-skills/` and not the commands they are generated from. Run `python3 scripts/generate_codex_compat.py` and start it again.

### How it differs from the Claude wrapper

- **It writes to disk.** The copy and the profile file stay in the Codex home between runs. Both are inert without `--profile`, and `--clean` removes them.
- **It is a copy, not a mount.** Edits reach Codex at the next start of the wrapper, as on Claude Code, but through a fresh copy each time.
- **Its bypass removes the sandbox too.** The wrapper passes `--dangerously-bypass-approvals-and-sandbox` for the reason the Claude wrapper skips permissions: the pipeline writes outside the workspace, calls `gh` and starts subagents. In Codex that one flag turns off the sandbox as well as the prompts. It is scoped to the wrapper, and the `yoloing-safe` hook is the remaining backstop only where that plugin is installed in Codex.
- **It uses Codex's one profile slot.** Starting it with your own `--profile` is refused. For that run, put what your profile sets into `config.toml`.
- **`plugin_commit` is `null`.** The copy is not a repository, so `_detect_plugin_commit()` has nothing to ask. The wrapper prints the commit it copied and writes it to `.dev-source` at the root of the copy, with a note when the working tree had uncommitted changes.

### Checking what a session loaded

Type `$` in the session and then `pirategoat`: the picker lists the plugin's skills, each with the arguments it takes at the start of its line. To see which build they come from:

```bash
cat "${CODEX_HOME:-$HOME/.codex}"/plugins/cache/*-dev/pirategoat-tools/*/.dev-source
```
