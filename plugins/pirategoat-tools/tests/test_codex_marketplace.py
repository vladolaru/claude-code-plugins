"""Repository-wide tests for generated Codex marketplace compatibility."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.pipeline_process import init_bare_repo


REPO_ROOT = Path(__file__).resolve().parents[3]
CLAUDE_MARKETPLACE = REPO_ROOT / ".claude-plugin" / "marketplace.json"
CODEX_MARKETPLACE = REPO_ROOT / ".agents" / "plugins" / "marketplace.json"
GENERATOR = REPO_ROOT / "scripts" / "generate_codex_compat.py"
GENERATED_MARKER = "GENERATED FILE - DO NOT EDIT"


def _canonical_plugins() -> list[dict]:
    return json.loads(CLAUDE_MARKETPLACE.read_text())["plugins"]


def test_generated_codex_output_matches_every_canonical_plugin():
    """One walk over every canonical plugin, checking the marketplace entry,
    the Codex manifest, and every command's generated skill adapter."""
    assert CODEX_MARKETPLACE.is_file()
    marketplace = json.loads(CODEX_MARKETPLACE.read_text())
    canonical = _canonical_plugins()

    assert marketplace["name"] == "vladolaru-claude-code-plugins"
    assert marketplace["interface"]["displayName"]
    assert [entry["name"] for entry in marketplace["plugins"]] == [
        entry["name"] for entry in canonical
    ]

    for entry, codex_entry in zip(canonical, marketplace["plugins"]):
        assert codex_entry["source"] == {
            "source": "local",
            "path": f"./plugins/{codex_entry['name']}",
        }
        assert codex_entry["policy"] == {
            "installation": "AVAILABLE",
            "authentication": "ON_INSTALL",
        }
        assert codex_entry["category"]

        plugin_root = REPO_ROOT / entry["source"].removeprefix("./")
        manifest_path = plugin_root / ".codex-plugin" / "plugin.json"
        assert manifest_path.is_file(), entry["name"]

        manifest = json.loads(manifest_path.read_text())
        assert manifest["name"] == entry["name"]
        assert manifest["version"] == entry["version"]
        assert manifest["description"] == entry["description"].replace("\u2014", "-")
        assert manifest["author"]["name"] == entry["author"]["name"]
        assert manifest["repository"] == entry["repository"]
        assert manifest["license"] == entry["license"]
        assert manifest["interface"]["displayName"]
        assert manifest["interface"]["shortDescription"]
        assert manifest["interface"]["developerName"] == entry["author"]["name"]
        assert sorted(path.name for path in manifest_path.parent.iterdir()) == [
            "plugin.json"
        ]

        if entry.get("commands"):
            assert manifest["skills"] == "./codex-skills/"
            assert (plugin_root / manifest["skills"]).is_dir()

        for command_ref in entry.get("commands", []):
            command_path = plugin_root / command_ref.removeprefix("./")
            skill_dir = (
                plugin_root
                / "codex-skills"
                / command_path.stem
            )
            skill_path = skill_dir / "SKILL.md"
            policy_path = skill_dir / "agents" / "openai.yaml"

            assert skill_path.is_file(), command_path
            skill_text = skill_path.read_text()
            assert GENERATED_MARKER in skill_text
            assert f"Source: {command_ref}" in skill_text
            assert f"name: {command_path.stem}" in skill_text
            assert "${CLAUDE_PLUGIN_ROOT}" not in skill_text
            assert "$ARGUMENTS" not in skill_text

            assert policy_path.is_file(), command_path
            policy_text = policy_path.read_text()
            assert GENERATED_MARKER in policy_text
            assert "allow_implicit_invocation: false" in policy_text
            assert not (
                plugin_root / "skills" / command_path.stem / "SKILL.md"
            ).exists()


def test_command_referenced_shared_skills_are_surfaced_to_codex():
    """A shared skill a command depends on is generated into codex-skills/ so
    Codex (which only loads codex-skills/) can resolve the delegated reference."""
    cases = [
        ("dex", "knowledge-capture", "./skills/knowledge-capture"),
        ("prompt-engineer", "prompt-engineer", "./skills/prompt-engineer"),
    ]
    for plugin_name, skill_name, source_ref in cases:
        plugin_root = REPO_ROOT / "plugins" / plugin_name
        surfaced = plugin_root / "codex-skills" / skill_name / "SKILL.md"
        assert surfaced.is_file(), surfaced
        text = surfaced.read_text()
        assert GENERATED_MARKER in text
        assert f"Source: {source_ref}" in text
        # Canonical frontmatter is preserved verbatim.
        assert f"name: {skill_name}" in text
        # The canonical skill remains the single source of truth.
        assert (plugin_root / "skills" / skill_name / "SKILL.md").is_file()


def test_surfaced_skill_includes_reference_assets():
    """A surfaced skill's sibling assets (files it reads via $SKILL_DIR) are
    copied alongside SKILL.md, so Codex reads don't fail on missing files."""
    plugin = REPO_ROOT / "plugins" / "prompt-engineer"
    skill = plugin / "codex-skills" / "prompt-engineer"

    def markdown_files(directory):
        return {
            path.relative_to(directory).as_posix()
            for path in directory.rglob("*.md")
            if path.is_file()
        }

    surfaced = markdown_files(skill / "references")
    canonical = markdown_files(plugin / "skills" / "prompt-engineer" / "references")
    assert surfaced == canonical

    declared = set(re.findall(
        r"\$SKILL_DIR/references/([\w./-]+)", (skill / "SKILL.md").read_text(),
    ))
    assert declared, "the surfaced skill should declare its reference reads"
    assert declared <= surfaced, f"unresolved reference reads: {sorted(declared - surfaced)}"


def test_unreferenced_shared_skills_are_not_surfaced_to_codex():
    """pirategoat's shared skills are not referenced by its command bodies, so
    they must not be pulled into Codex — surfacing is dependency-scoped."""
    codex_skills = REPO_ROOT / "plugins" / "pirategoat-tools" / "codex-skills"
    generated = {p.name for p in codex_skills.iterdir() if p.is_dir()}
    # Only the seven review/utility command adapters, no shared skills.
    assert "testing-patterns" not in generated
    assert "software-architecture" not in generated
    assert "using-figma" not in generated


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_codex_compat", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    # Dataclass string annotations need the cache entry during module execution.
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
    return module


def test_arguments_substitution_respects_word_boundary():
    """`$ARGUMENTS` is rewritten but `$ARGUMENTS_LIST` (a longer name) is not."""
    gen = _load_generator()
    out = gen.translate_command_body(
        "run $ARGUMENTS then read $ARGUMENTS_LIST\n",
        plugin_name="example",
        command_stems=[],
    )
    assert "${CODEX_SKILL_ARGUMENTS}" in out
    assert "$ARGUMENTS_LIST" in out
    assert "${CODEX_SKILL_ARGUMENTS}_LIST" not in out


def test_pipeline_injection_fails_loudly_on_pattern_drift():
    """A pirategoat command that calls the pipeline but no longer matches the
    injection pattern must raise, not silently drop `--host codex`."""
    gen = _load_generator()
    with pytest.raises(ValueError, match="host codex"):
        gen.translate_command_body(
            "python3 ${CLAUDE_PLUGIN_ROOT}/scripts/review/pipeline.py --step 1\n",
            plugin_name="pirategoat-tools",
            command_stems=[],
        )


def test_pipeline_injection_skips_non_pipeline_commands():
    """Pirategoat commands that never call the pipeline (copy-as, switch-to)
    legitimately lack the pattern and must not raise."""
    gen = _load_generator()
    out = gen.translate_command_body(
        "Copy content to the clipboard. No pipeline here.\n",
        plugin_name="pirategoat-tools",
        command_stems=[],
    )
    assert "clipboard" in out


def test_review_command_adapters_select_codex_host():
    plugin_root = REPO_ROOT / "plugins" / "pirategoat-tools"
    for command_name in ("pr-review", "full-code-review", "code-review"):
        text = (
            plugin_root
            / "codex-skills"
            / command_name
            / "SKILL.md"
        ).read_text()
        assert "--host codex" in text


def test_generated_skills_never_reference_claude_session_id():
    """CLAUDE_SESSION_ID is Claude-host vocabulary. A generated Codex
    skill that passes it hands the pipeline an empty session ID and
    silently kills transcript correlation. The three review adapters must
    pass the verified Codex thread identity, while every generated skill
    remains free of the Claude-only variable."""
    review_skill_paths = [
        REPO_ROOT
        / "plugins"
        / "pirategoat-tools"
        / "codex-skills"
        / command_name
        / "SKILL.md"
        for command_name in ("pr-review", "full-code-review", "code-review")
    ]
    for skill_path in review_skill_paths:
        skill_text = skill_path.read_text(encoding="utf-8")
        assert '--session-id "${CODEX_THREAD_ID}"' in skill_text, skill_path

    skill_files = sorted(REPO_ROOT.glob("plugins/*/codex-skills/*/SKILL.md"))
    assert skill_files, "generated skill inventory is empty"
    offenders = [
        str(path)
        for path in skill_files
        if "CLAUDE_SESSION_ID" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_canonical_skills_use_host_neutral_skill_directory():
    for skill_path in REPO_ROOT.glob("plugins/*/skills/*/SKILL.md"):
        text = skill_path.read_text()
        assert "${CLAUDE_SKILL_DIR}" not in text, skill_path


def test_generated_codex_compatibility_files_are_current():
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_gitignored_dotfiles_are_not_surfaced_skill_assets(tmp_path, monkeypatch):
    """Skip ignored binary junk and carry tracked dotfiles into the adapter."""
    init_bare_repo(tmp_path)
    (tmp_path / ".gitignore").write_bytes((REPO_ROOT / ".gitignore").read_bytes())
    plugin_root = tmp_path / "plugins" / "example"
    commands = plugin_root / "commands"
    commands.mkdir(parents=True)
    (commands / "run.md").write_text("Use the guide skill.\n")
    skill_dir = plugin_root / "skills" / "guide"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("Read the .reference file.\n")
    (skill_dir / ".DS_Store").write_bytes(b"Bud1\x00\x01\x86\x99junk")
    reference = skill_dir / ".reference"
    reference.write_text("Skill reference text.\n")
    subprocess.run(
        ["git", "add", "--force", "--", str(reference.relative_to(tmp_path))],
        cwd=tmp_path, check=True, capture_output=True,
    )

    gen = _load_generator()
    monkeypatch.setattr(gen, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        gen, "CODEX_MARKETPLACE_PATH", tmp_path / CODEX_MARKETPLACE.relative_to(REPO_ROOT)
    )
    canonical = {
        "name": "example-marketplace",
        "plugins": [{
            "name": "example",
            "source": "./plugins/example",
            "description": "Example plugin",
            "version": "1.0.0",
            "commands": ["./commands/run.md"],
            "skills": ["./skills/guide"],
        }],
    }
    generated = {item.path: item.content for item in gen.expected_files(canonical)}
    adapter = plugin_root / "codex-skills" / "guide"
    assert adapter / ".DS_Store" not in generated
    assert generated[adapter / ".reference"] == "Skill reference text.\n"


@pytest.fixture
def generated_skill(tmp_path, monkeypatch):
    """(generator, skill folder, expected files) of one generated, staged skill."""
    gen = _load_generator()
    init_bare_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("*.log\n")
    monkeypatch.setattr(gen, "REPO_ROOT", tmp_path)
    skill = tmp_path / "plugins" / "example" / "codex-skills" / "Demo"
    old = [
        gen.ExpectedFile(
            skill / "SKILL.md",
            f"{gen.GENERATED_MARKER} {gen.GENERATED_SKILL_SOURCE_PREFIXES[1]}",
        ),
        gen.ExpectedFile(skill / "references" / "old.md", "text"),
        gen.ExpectedFile(skill / "references" / "topic.md", "text"),
        gen.ExpectedFile(skill / "notes" / "page.md", "text"),
    ]
    gen.write(old)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    return gen, skill, old


def test_a_renamed_skill_asset_leaves_no_old_copy(generated_skill):
    """The old copy of a renamed reference used to stay in the Codex skill,
    and `--check` called the folder current. `topic.md` and `notes` change only
    their case, which is the same path on a disk that ignores case."""
    gen, skill, old = generated_skill
    renamed = [
        old[0],
        gen.ExpectedFile(skill / "references" / "new.md", "text"),
        gen.ExpectedFile(skill / "references" / "Topic.md", "text"),
        gen.ExpectedFile(skill / "Notes" / "page.md", "text"),
    ]

    assert gen.check(renamed) == 1
    gen.write(renamed)
    assert sorted(p.name for p in (skill / "references").iterdir()) == ["Topic.md", "new.md"]
    assert sorted(p.name for p in skill.iterdir()) == ["Notes", "SKILL.md", "references"]
    assert gen.check(renamed) == 0


def test_a_skill_and_its_asset_renamed_together(generated_skill):
    """On a disk that ignores case, a skill renamed only in case is found under
    both spellings, so its old asset is listed twice and removed once."""
    gen, skill, old = generated_skill
    renamed = [
        gen.ExpectedFile(skill.with_name("demo") / "SKILL.md", old[0].content),
        gen.ExpectedFile(skill.with_name("demo") / "references" / "new.md", "text"),
    ]

    gen.write(renamed)
    assert [p.name for p in skill.parent.iterdir()] == ["demo"]
    assert gen.check(renamed) == 0


def test_cleanup_removes_nothing_it_cannot_vouch_for(generated_skill, tmp_path, monkeypatch):
    """Not what git ignores, in a live skill or an obsolete one, even when the
    shell points git at another work tree, not what a link leads to, and
    nothing at all when git cannot say."""
    gen, skill, old = generated_skill
    obsolete = gen.ExpectedFile(skill.with_name("obsolete") / "SKILL.md", old[0].content)
    gen.write([*old, obsolete])
    ignored = skill / "run.log"
    ignored.write_text("")
    ignored_in_obsolete = obsolete.path.with_name("run.log")
    ignored_in_obsolete.write_text("")
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(skill / "references", elsewhere)
    shutil.rmtree(skill / "references")
    (skill / "references").symlink_to(elsewhere)
    linked = skill.parent / "linked"
    linked.symlink_to(elsewhere)
    monkeypatch.setenv("GIT_WORK_TREE", str(elsewhere))

    gen.write([old[0], gen.ExpectedFile(linked / "SKILL.md", "skill")])
    assert ignored.exists()
    assert not obsolete.path.exists()
    assert ignored_in_obsolete.exists()
    assert (elsewhere / "old.md").exists()

    gen.gitignored.cache_clear()
    shutil.rmtree(tmp_path / ".git")
    with pytest.raises(OSError):
        gen.write([old[0]])
    assert ignored.exists()


def test_skill_and_command_sharing_a_name_fail_generation(tmp_path):
    """A shared skill and a command with the same name both generate
    codex-skills/<name>/SKILL.md; the second silently overwrote the first
    and `--check` could never pass (critic finding, 2026-10-08)."""
    gen = _load_generator()
    root = tmp_path / "plugin"
    (root / "commands").mkdir(parents=True)
    (root / "commands" / "same.md").write_text(
        "---\ndescription: d\n---\nUse the same skill.\n"
    )
    (root / "skills" / "same").mkdir(parents=True)
    (root / "skills" / "same" / "SKILL.md").write_text(
        "---\nname: same\ndescription: d\n---\nBody\n"
    )
    canonical = {
        "name": "m",
        "plugins": [
            {
                "name": "p",
                "source": str(root),
                "description": "d",
                "version": "1.0.0",
                "commands": ["./commands/same.md"],
                "skills": ["./skills/same"],
            }
        ],
    }
    with pytest.raises(ValueError, match="same file"):
        gen.expected_files(canonical)


# --- Short descriptions: what a person reads in Codex's skill picker --------


def test_a_long_description_is_cut_at_the_end_of_a_clause():
    """The old cut stopped mid-phrase and added a period, so a picker showed
    "Run a full review on the current branch's changes (no PR." as if it were
    a sentence."""
    gen = _load_generator()
    assert gen.short_description(
        "Switch to a branch or PR (by number or URL) - handles dirty state, "
        "remote sync, fork remotes, and post-switch context",
        80,
    ) == "Switch to a branch or PR (by number or URL)"
    assert gen.short_description(
        "Copy content to clipboard formatted for the target destination "
        "(markdown by default, Slack mrkdwn when specified)",
        80,
    ) == "Copy content to clipboard formatted for the target destination"
    assert gen.short_description(
        "Keeps your Mac awake during sessions using caffeinate. Supports "
        "multiple tabs and handles crashes.",
        60,
    ) == "Keeps your Mac awake during sessions using caffeinate"


def test_a_clause_is_never_cut_inside_parentheses():
    gen = _load_generator()
    assert gen.short_description(
        "Review the branch against its base (a range - or a branch name) and "
        "write the findings to a file in the run directory",
        60,
    ) == "Review the branch against its base"


def test_a_description_with_no_clause_to_cut_at_says_it_was_cut():
    gen = _load_generator()
    short = gen.short_description(
        "Analyze the current PR branch and update the PR description with an "
        "accurate summary proportional to PR size",
        60,
    )
    assert short == "Analyze the current PR branch and update the PR..."


def test_a_lone_early_clause_does_not_throw_the_rest_away():
    """"YOLO mode safety net" alone says less than the cut sentence does."""
    gen = _load_generator()
    short = gen.short_description(
        "YOLO mode safety net - guardrails that block destructive commands "
        "before they run in any session on this machine",
        90,
    )
    assert short.startswith("YOLO mode safety net - guardrails")
    assert short.endswith("...")


def test_a_commands_argument_hint_leads_its_short_description():
    """Codex has no parameter preview for a skill. Its picker shows this one
    line beside the skill's name and cuts it at the terminal's width, so the
    hint goes first: a hint at the end is the first thing a narrow window
    drops."""
    gen = _load_generator()
    assert gen.command_short_description(
        "Verify a PR by running it in the clone's local environment - follows "
        "the PR's testing instructions end to end",
        "[PR_URL_or_number] [battle]",
    ) == (
        "[PR_URL_or_number] [battle] - "
        "Verify a PR by running it in the clone's local environment"
    )


def test_a_long_argument_hint_takes_room_from_the_description():
    gen = _load_generator()
    hint = "[PR_URL_or_number] [battle] [quick] [refresh deps]"
    line = gen.command_short_description(
        "Review a PR and then verify it by running it - the review pipeline "
        "followed by the runtime verification, with adversarial testing of "
        "the changes when battle is asked for",
        hint,
    )
    assert line == f"{hint} - Review a PR and then verify it by running it"
    assert len(line) <= gen.SHORT_DESCRIPTION_LIMIT


def test_a_command_without_a_hint_gets_its_description_alone():
    gen = _load_generator()
    assert gen.command_short_description("Show the health report.", "") == (
        "Show the health report."
    )


def test_every_declared_argument_hint_reaches_the_codex_picker():
    gen = _load_generator()
    checked = 0
    for entry in _canonical_plugins():
        plugin_root = REPO_ROOT / entry["source"].removeprefix("./")
        for command_ref in entry.get("commands", []):
            command_path = plugin_root / command_ref.removeprefix("./")
            frontmatter, _ = gen.parse_command(command_path)
            hint = frontmatter.get("argument-hint")
            if not hint:
                continue
            policy = (
                plugin_root / "codex-skills" / command_path.stem / "agents"
                / "openai.yaml"
            ).read_text()
            assert (
                f"short_description: {json.dumps(hint)[:-1]} - " in policy
            ), command_path
            checked += 1
    assert checked, "no command declares an argument-hint; the test checks nothing"
