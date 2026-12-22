#!/usr/bin/env python3
"""Generate Codex compatibility files from canonical Claude plugin sources."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
CLAUDE_MARKETPLACE_PATH = REPO_ROOT / ".claude-plugin" / "marketplace.json"
CODEX_MARKETPLACE_PATH = REPO_ROOT / ".agents" / "plugins" / "marketplace.json"
GENERATED_MARKER = "GENERATED FILE - DO NOT EDIT"
GENERATED_SKILL_SOURCE_PREFIXES = (
    "<!-- Source: ./commands/",
    "<!-- Source: ./skills/",
)

CATEGORY_MAP = {
    "development-tools": "Developer Tools",
    "productivity": "Productivity",
    "security": "Security",
}

DISPLAY_NAME_OVERRIDES = {
    "dex": "DEX",
    "pirategoat-tools": "Pirategoat Tools",
    "yoloing-safe": "YOLOing Safe",
}

DEFAULT_PROMPT_OVERRIDES = {
    "caffeinate-claude": "Keep this Codex session awake while it works.",
    "yoloing-safe": "Use YOLOing Safe guardrails while working in this repository.",
}

# Codex takes up to 1,024 characters for a short description, but shows it on
# one row beside a name, so this is the budget for a row a person can read.
SHORT_DESCRIPTION_LIMIT = 120
# Where a description may end early and still read as a complete phrase.
CLAUSE_SEPARATORS = (" - ", ". ", "; ", " (")
# ASCII, like the rest of the punctuation `normalize_text` leaves behind.
CUT_MARK = "..."


@dataclass(frozen=True)
class ExpectedFile:
    path: Path
    content: str


def normalize_text(value: str) -> str:
    """Normalize punctuation in newly generated files."""
    return value.replace("\u2014", "-")


@lru_cache(maxsize=None)
def gitignored(path: Path) -> bool:
    """Return whether Git's ignore rules match ``path``.

    Raises when Git cannot say: a file is removed on a "no", so a failure must
    never read as one. Nor may another repository's "no", so a repository the
    shell chose for Git is left out and ``cwd`` decides.
    """
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--", str(path.relative_to(REPO_ROOT))],
        cwd=REPO_ROOT,
        env={
            name: value for name, value in os.environ.items()
            if name not in ("GIT_DIR", "GIT_WORK_TREE")
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode not in (0, 1):
        raise OSError(f"git check-ignore failed: {result.stderr.strip()}")
    return result.returncode == 0


def display_name(plugin_name: str) -> str:
    return DISPLAY_NAME_OVERRIDES.get(
        plugin_name,
        plugin_name.replace("-", " ").title(),
    )


def short_description(description: str, limit: int = SHORT_DESCRIPTION_LIMIT) -> str:
    """``description``, shortened to ``limit`` characters when it is longer.

    The limit is this generator's own; it is not the width of a row in Codex,
    which still cuts a line wider than its window. A description that fits is
    returned as written. A longer one is cut at the
    end of the longest clause that fits, so the reader gets a complete phrase.
    A clause shorter than a third of the limit says too little to stand for the
    rest, and one that would leave a parenthesis open is not a clause; when no
    other is left, the cut falls at a word and ``CUT_MARK`` says so. The result
    never ends in a period the author did not write.
    """
    description = normalize_text(description).strip()
    if len(description) <= limit:
        return description

    clause_end = 0
    for separator in CLAUSE_SEPARATORS:
        position = description.find(separator)
        while position != -1 and position <= limit:
            clause = description[:position]
            if clause.count("(") == clause.count(")"):
                clause_end = max(clause_end, position)
            position = description.find(separator, position + 1)
    if clause_end >= limit // 3:
        return description[:clause_end].rstrip(".,;:")

    words = description[: limit - len(CUT_MARK)].rsplit(" ", 1)[0]
    return words.rstrip(" .,;:(-") + CUT_MARK


def command_short_description(description: str, argument_hint: str) -> str:
    """A command's line in Codex's skill picker: its arguments, then what it does.

    Codex has no parameter preview for a skill. Its picker shows
    ``interface.short_description`` beside the skill's name, so that line is
    the only place the command's ``argument-hint`` can reach the person typing.
    The picker cuts a row that is wider than the terminal at its end, so the
    hint comes first, where Claude Code also shows it: right after the name.
    The description takes the room the hint leaves, down to a third of the
    limit.
    """
    argument_hint = normalize_text(argument_hint).strip()
    if not argument_hint:
        return short_description(description)
    lead = f"{argument_hint} - "
    room = max(SHORT_DESCRIPTION_LIMIT - len(lead), SHORT_DESCRIPTION_LIMIT // 3)
    return lead + short_description(description, room)


def load_marketplace() -> dict:
    marketplace = json.loads(CLAUDE_MARKETPLACE_PATH.read_text())
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list) or not plugins:
        raise ValueError("Canonical marketplace must contain a non-empty plugins list")

    seen: set[str] = set()
    for entry in plugins:
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Every canonical plugin must have a name")
        if name in seen:
            raise ValueError(f"Duplicate canonical plugin name: {name}")
        seen.add(name)

        expected_source = f"./plugins/{name}"
        if entry.get("source") != expected_source:
            raise ValueError(
                f"{name}: source must be {expected_source}, got {entry.get('source')}"
            )
        plugin_root = REPO_ROOT / expected_source.removeprefix("./")
        if not plugin_root.is_dir():
            raise ValueError(f"{name}: plugin source directory does not exist")

    return marketplace


def render_codex_marketplace(canonical: dict) -> str:
    entries = []
    for plugin in canonical["plugins"]:
        entries.append(
            {
                "name": plugin["name"],
                "source": {
                    "source": "local",
                    "path": plugin["source"],
                },
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_INSTALL",
                },
                "category": CATEGORY_MAP.get(
                    plugin.get("category", ""),
                    display_name(plugin.get("category", "Other")),
                ),
            }
        )

    result = {
        "name": canonical["name"],
        "interface": {
            "displayName": "Vlad Olaru's Claude Code and Codex Plugins",
        },
        "plugins": entries,
    }
    return json.dumps(result, indent=2, ensure_ascii=False) + "\n"


def render_manifest(plugin: dict) -> str:
    name = plugin["name"]
    description = normalize_text(plugin["description"])
    author = plugin.get("author") or {}
    author_name = author.get("name") or "Vlad Olaru"
    repository = plugin.get("repository") or (
        "https://github.com/vladolaru/claude-code-plugins"
    )

    manifest = {
        "name": name,
        "version": plugin["version"],
        "description": description,
        "author": {
            "name": author_name,
            "url": "https://github.com/vladolaru",
        },
        "homepage": repository,
        "repository": repository,
        "license": plugin.get("license", "MIT"),
        "keywords": plugin.get("keywords", []),
    }
    if plugin.get("commands"):
        manifest["skills"] = "./codex-skills/"

    capabilities = []
    if plugin.get("skills") or plugin.get("commands"):
        capabilities.extend(["Read", "Write"])
    plugin_root = REPO_ROOT / plugin["source"].removeprefix("./")
    if (plugin_root / "hooks" / "hooks.json").is_file():
        capabilities.append("Hooks")

    interface = {
        "displayName": display_name(name),
        "shortDescription": short_description(description),
        "longDescription": description,
        "developerName": author_name,
        "category": CATEGORY_MAP.get(
            plugin.get("category", ""),
            display_name(plugin.get("category", "Other")),
        ),
        "capabilities": capabilities,
        "websiteURL": repository,
    }
    commands = plugin.get("commands", [])
    if commands:
        interface["defaultPrompt"] = [
            f"Use ${name}:{Path(command).stem}."
            for command in commands[:3]
        ]
    else:
        interface["defaultPrompt"] = [
            DEFAULT_PROMPT_OVERRIDES.get(
                name,
                f"Use {display_name(name)} for this task.",
            )
        ]
    manifest["interface"] = interface

    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def parse_command(path: Path) -> tuple[dict[str, str], str]:
    text = path.read_text()
    if not text.startswith("---\n"):
        return {}, text

    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError(f"{path}: unterminated frontmatter")

    frontmatter: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        frontmatter[key.strip()] = value.strip().strip("\"'")
    return frontmatter, text[end + 5 :]


def rewrite_same_plugin_commands(
    body: str,
    *,
    plugin_name: str,
    command_stems: list[str],
) -> str:
    for stem in sorted(command_stems, key=len, reverse=True):
        candidates = (f"/{plugin_name}:{stem}", f"/{stem}")
        for candidate in candidates:
            body = re.sub(
                rf"(?<![A-Za-z0-9_]){re.escape(candidate)}(?![A-Za-z0-9_-])",
                f"${plugin_name}:{stem}",
                body,
            )
    return body


CODEX_PLUGIN_ROOT_ASSIGN = (
    'CODEX_PLUGIN_ROOT="<absolute plugin root: two directories above the '
    'directory containing this SKILL.md>"'
)


def inject_codex_plugin_root(body: str) -> str:
    """Make generated shell examples self-contained.

    Codex does not export ``CODEX_PLUGIN_ROOT`` into the shell, so any ``bash``
    block that references it must assign it first. Prepend an explicit
    assignment to every shell fence that uses ``${CODEX_PLUGIN_ROOT}`` without
    already assigning it. Non-shell fences and their contents pass through
    unchanged.
    """
    lines = body.split("\n")
    result: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        fence_lang = (
            stripped[3:].strip().lower() if stripped.startswith("```") else None
        )
        if fence_lang:
            block: list[str] = []
            j = i + 1
            while j < n and lines[j].strip() != "```":
                block.append(lines[j])
                j += 1
            uses_root = any("${CODEX_PLUGIN_ROOT}" in b for b in block)
            assigns_root = any(
                b.lstrip().startswith("CODEX_PLUGIN_ROOT=") for b in block
            )
            if (
                fence_lang in ("bash", "sh", "shell")
                and uses_root
                and not assigns_root
            ):
                indent = ""
                for b in block:
                    if b.strip():
                        indent = b[: len(b) - len(b.lstrip())]
                        break
                block = [indent + CODEX_PLUGIN_ROOT_ASSIGN] + block
            result.append(line)
            result.extend(block)
            if j < n:
                result.append(lines[j])
            i = j + 1
            continue
        result.append(line)
        i += 1
    return "\n".join(result)


def translate_command_body(
    body: str,
    *,
    plugin_name: str,
    command_stems: list[str],
) -> str:
    body = normalize_text(body)
    body = body.replace("${CLAUDE_PLUGIN_ROOT}", "${CODEX_PLUGIN_ROOT}")
    # Host session identity: Claude exposes CLAUDE_SESSION_ID; Codex
    # exposes CODEX_THREAD_ID (verified 2026-08-02 via `codex exec` env
    # dump). Translate so generated skills correlate transcripts on both
    # hosts instead of passing an empty Claude-only variable.
    body = body.replace("${CLAUDE_SESSION_ID}", "${CODEX_THREAD_ID}")
    # Word-boundary match so `$ARGUMENTS_LIST` etc. are not rewritten to
    # `${CODEX_SKILL_ARGUMENTS}_LIST`.
    body = re.sub(r"\$ARGUMENTS\b", "${CODEX_SKILL_ARGUMENTS}", body)
    body = body.replace("AskUserQuestion", "the host's user-input mechanism")
    body = rewrite_same_plugin_commands(
        body,
        plugin_name=plugin_name,
        command_stems=command_stems,
    )

    if plugin_name == "pirategoat-tools":
        pattern = "scripts/review/pipeline.py \\\n"
        injected = body.replace(
            pattern,
            "scripts/review/pipeline.py \\\n  --host codex \\\n",
        )
        # Fail loudly if a command that invokes the pipeline no longer matches
        # the injection pattern (e.g. reformatted continuation) — otherwise the
        # adapter would silently drop `--host codex`. Commands that never call
        # the pipeline (copy-as, switch-to, ...) legitimately lack the pattern.
        if injected == body and "scripts/review/pipeline.py" in body:
            raise ValueError(
                f"{plugin_name}: pipeline.py invocation found but the "
                "'--host codex' injection pattern did not match; the command "
                "body may have been reformatted."
            )
        body = injected

    body = inject_codex_plugin_root(body)

    return body.rstrip() + "\n"


def render_command_skill(
    *,
    plugin_name: str,
    command_ref: str,
    command_path: Path,
    command_stems: list[str],
) -> str:
    frontmatter, body = parse_command(command_path)
    description = frontmatter.get("description") or (
        command_path.stem.replace("-", " ").replace("_", " ")
    )
    translated = translate_command_body(
        body,
        plugin_name=plugin_name,
        command_stems=command_stems,
    )

    return (
        "---\n"
        f"name: {command_path.stem}\n"
        f"description: {json.dumps(normalize_text(description), ensure_ascii=False)}\n"
        "---\n\n"
        f"<!-- {GENERATED_MARKER} -->\n"
        f"<!-- Source: {command_ref} -->\n\n"
        "## Codex Host Adapter\n\n"
        "This skill is generated from the canonical Claude Code command named "
        f"above. To execute it in Codex:\n\n"
        "1. Treat the text supplied after the skill mention as the invocation "
        "arguments. Substitute that exact text for "
        "`${CODEX_SKILL_ARGUMENTS}` before executing shell commands.\n"
        "2. Resolve `CODEX_PLUGIN_ROOT` to the absolute plugin root. The loaded "
        "skill directory is `<plugin-root>/codex-skills/<skill-name>`, so the "
        "plugin root is two directories above the directory containing this "
        "`SKILL.md`.\n"
        "3. Assign both variables explicitly in any shell call that uses them. "
        "Codex does not export these instruction variables automatically.\n"
        "4. Use Codex's available user-input and subagent tools when the "
        "workflow requests them.\n"
        "5. Follow the canonical workflow below without skipping its gates or "
        "artifact checks.\n\n"
        "## Canonical Workflow\n\n"
        f"{translated}"
    )


def render_shared_skill(
    *,
    plugin_name: str,
    skill_ref: str,
    skill_path: Path,
    command_stems: list[str],
) -> str:
    """Surface a canonical shared skill to Codex.

    Codex only loads skills under ``codex-skills/``, so a shared skill that a
    command depends on (references by name) is unavailable there unless it is
    generated into that tree. The skill's own frontmatter is preserved verbatim
    (it may use YAML block scalars); only the body is host-translated.
    """
    text = normalize_text(skill_path.read_text())
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end == -1:
            raise ValueError(f"{skill_path}: unterminated frontmatter")
        frontmatter = text[: end + 5]
        body = text[end + 5 :]
    else:
        frontmatter = ""
        body = text

    translated = translate_command_body(
        body,
        plugin_name=plugin_name,
        command_stems=command_stems,
    )
    marker = f"<!-- {GENERATED_MARKER} -->\n<!-- Source: {skill_ref} -->\n"
    if frontmatter:
        return f"{frontmatter}\n{marker}\n{translated}"
    return f"{marker}\n{translated}"


def render_openai_yaml(
    plugin_name: str, command_stem: str, description: str, argument_hint: str
) -> str:
    default_prompt = f"Use ${plugin_name}:{command_stem}."
    return (
        f"# {GENERATED_MARKER}\n"
        f"# Source: ./commands/{command_stem}.md\n"
        "interface:\n"
        f"  display_name: {json.dumps(display_name(command_stem))}\n"
        "  short_description: "
        f"{json.dumps(command_short_description(description, argument_hint))}\n"
        f"  default_prompt: {json.dumps(default_prompt)}\n"
        "policy:\n"
        "  allow_implicit_invocation: false\n"
    )


def expected_files(canonical: dict) -> list[ExpectedFile]:
    files = [
        ExpectedFile(
            CODEX_MARKETPLACE_PATH,
            render_codex_marketplace(canonical),
        )
    ]

    for plugin in canonical["plugins"]:
        plugin_root = REPO_ROOT / plugin["source"].removeprefix("./")
        files.append(
            ExpectedFile(
                plugin_root / ".codex-plugin" / "plugin.json",
                render_manifest(plugin),
            )
        )

        command_refs = plugin.get("commands", [])
        command_stems = [Path(ref).stem for ref in command_refs]
        for command_ref in command_refs:
            command_path = plugin_root / command_ref.removeprefix("./")
            if not command_path.is_file():
                raise ValueError(
                    f"{plugin['name']}: command does not exist: {command_ref}"
                )
            frontmatter, _ = parse_command(command_path)
            description = frontmatter.get("description") or command_path.stem.replace(
                "-", " "
            )
            skill_root = (
                plugin_root
                / "codex-skills"
                / command_path.stem
            )
            files.extend(
                [
                    ExpectedFile(
                        skill_root / "SKILL.md",
                        render_command_skill(
                            plugin_name=plugin["name"],
                            command_ref=command_ref,
                            command_path=command_path,
                            command_stems=command_stems,
                        ),
                    ),
                    ExpectedFile(
                        skill_root / "agents" / "openai.yaml",
                        render_openai_yaml(
                            plugin["name"],
                            command_path.stem,
                            description,
                            frontmatter.get("argument-hint", ""),
                        ),
                    ),
                ]
            )

        # Surface shared skills a command depends on (references by name).
        # Codex only loads codex-skills/, so a command that delegates to a
        # canonical skills/ skill would otherwise have no access to it.
        skill_refs = plugin.get("skills", [])
        if skill_refs and command_refs:
            command_blob = "\n".join(
                (plugin_root / ref.removeprefix("./")).read_text()
                for ref in command_refs
            )
            for skill_ref in skill_refs:
                skill_name = Path(skill_ref).name
                if skill_name not in command_blob:
                    continue
                skill_dir = plugin_root / skill_ref.removeprefix("./")
                skill_md = skill_dir / "SKILL.md"
                if not skill_md.is_file():
                    raise ValueError(
                        f"{plugin['name']}: skill does not exist: {skill_ref}"
                    )
                codex_skill_dir = plugin_root / "codex-skills" / skill_name
                files.append(
                    ExpectedFile(
                        codex_skill_dir / "SKILL.md",
                        render_shared_skill(
                            plugin_name=plugin["name"],
                            skill_ref=skill_ref,
                            skill_path=skill_md,
                            command_stems=command_stems,
                        ),
                    )
                )
                # Copy sibling assets the skill reads via `$SKILL_DIR`
                # (references/, etc.) — Codex only has the codex-skills/ copy.
                for asset in sorted(skill_dir.rglob("*")):
                    if not asset.is_file() or asset.name == "SKILL.md":
                        continue
                    # Gitignored dot-prefixed entries (.DS_Store and friends)
                    # are machine artifacts, not skill assets — and often not
                    # even text, so reading them would crash the generator.
                    relative_asset = asset.relative_to(skill_dir)
                    if any(
                        part.startswith(".") for part in relative_asset.parts
                    ) and gitignored(asset):
                        continue
                    files.append(
                        ExpectedFile(
                            codex_skill_dir / relative_asset,
                            normalize_text(asset.read_text()),
                        )
                    )

    seen: set[Path] = set()
    duplicates: list[str] = []
    for item in files:
        if item.path in seen and str(item.path) not in duplicates:
            duplicates.append(str(item.path))
        seen.add(item.path)
    if duplicates:
        raise ValueError(
            "two sources generate the same file (a skill and a command "
            "sharing a name?): " + ", ".join(duplicates)
        )
    return files


def stale_generated_paths(expected: list[ExpectedFile]) -> list[Path]:
    """Skill folders nothing generates any more, and files left in live ones.

    A generated skill folder holds generated files only, so any other file in
    it is the old copy of a renamed or deleted source, unless Git ignores it.
    The files are the ones on disk, spelled as they are there, and nothing
    behind a link counts: what a link leads to is not in the folder.
    """
    expected_paths = {item.path for item in expected}
    expected_skills = {
        item.path.parent
        for item in expected
        if item.path.name == "SKILL.md"
    }
    stale: list[Path] = []
    patterns = (
        "plugins/*/skills/*/SKILL.md",
        "plugins/*/.codex-plugin/skills/*/SKILL.md",
        "plugins/*/codex-skills/*/SKILL.md",
    )
    for pattern in patterns:
        for skill_path in REPO_ROOT.glob(pattern):
            try:
                head = skill_path.read_text()[:500]
            except OSError:
                continue
            if (
                GENERATED_MARKER in head
                and any(prefix in head for prefix in GENERATED_SKILL_SOURCE_PREFIXES)
                and skill_path.parent not in expected_skills
            ):
                stale.append(skill_path.parent)
    root = REPO_ROOT.resolve()
    for skill_dir in expected_skills:
        if skill_dir.resolve() != root / skill_dir.relative_to(REPO_ROOT):
            continue
        for folder, _, names in os.walk(skill_dir):
            for path in (Path(folder, name) for name in names):
                if path not in expected_paths and not gitignored(path):
                    stale.append(path)
    return sorted(stale)


def empty_legacy_skill_dirs() -> list[Path]:
    """Find empty skill directories left by an older generator layout."""
    return sorted(
        path
        for path in REPO_ROOT.glob("plugins/*/.codex-plugin/skills")
        if path.is_dir() and not any(path.iterdir())
    )


def check(expected: list[ExpectedFile]) -> int:
    failures: list[str] = []
    for item in expected:
        if not item.path.is_file():
            failures.append(f"MISSING {item.path.relative_to(REPO_ROOT)}")
        elif item.path.read_text() != item.content:
            failures.append(f"STALE {item.path.relative_to(REPO_ROOT)}")

    for stale in stale_generated_paths(expected):
        failures.append(f"UNEXPECTED {stale.relative_to(REPO_ROOT)}")
    for empty_dir in empty_legacy_skill_dirs():
        failures.append(f"UNEXPECTED {empty_dir.relative_to(REPO_ROOT)}")

    if failures:
        print("\n".join(failures))
        print("Run: python3 scripts/generate_codex_compat.py")
        return 1

    print(f"Codex compatibility files are current ({len(expected)} files).")
    return 0


def write(expected: list[ExpectedFile]) -> int:
    changed = 0
    for stale in stale_generated_paths(expected):
        if stale.is_dir():
            shutil.rmtree(stale)
        else:
            stale.unlink(missing_ok=True)  # it may have gone with its folder
            # An emptied folder would lend its old spelling to a renamed one.
            with contextlib.suppress(OSError):
                os.removedirs(stale.parent)
        print(f"REMOVED {stale.relative_to(REPO_ROOT)}")
        changed += 1
    for empty_dir in empty_legacy_skill_dirs():
        empty_dir.rmdir()
        print(f"REMOVED {empty_dir.relative_to(REPO_ROOT)}")
        changed += 1

    for item in expected:
        if item.path.is_file() and item.path.read_text() == item.content:
            continue
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.write_text(item.content)
        print(f"WROTE {item.path.relative_to(REPO_ROOT)}")
        changed += 1

    print(f"Codex compatibility generation complete ({changed} changes).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate Codex compatibility files from Claude plugin sources"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail when generated files are missing, stale, or unexpected",
    )
    args = parser.parse_args()

    try:
        canonical = load_marketplace()
        expected = expected_files(canonical)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    return check(expected) if args.check else write(expected)


if __name__ == "__main__":
    raise SystemExit(main())
