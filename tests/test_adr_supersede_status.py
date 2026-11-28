"""Superseded ADRs stay visibly superseded across hooks and adapter instructions."""

import json
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HOOK = ROOT / "core" / "hooks" / "memory-search.py"
_memory_search_spec = importlib.util.spec_from_file_location("memory_search", HOOK)
memory_search = importlib.util.module_from_spec(_memory_search_spec)
_memory_search_spec.loader.exec_module(memory_search)
sys.path.insert(0, str(ROOT / "core" / "scripts"))
sys.path.insert(0, str(ROOT / "core" / "hooks"))

import adr_index  # noqa: E402
import reflect  # noqa: E402


def _adr(adr_id, *, status="active", supersedes="[]", kind="decision", chain="example"):
    return (
        "---\n"
        f"name: {adr_id}\n"
        f"type: {kind}\n"
        f"id: {adr_id}\n"
        f"chain: {chain}\n"
        f"status: {status}\n"
        f"supersedes: {supersedes}\n"
        f"description: Decision {adr_id}\n"
        "keywords: [example]\n"
        "---\n"
        "## Context\nContext text.\n"
    )


class AdrIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.memory = self.root / ".claude" / "memory"
        self.decisions = self.memory / "decisions"
        self.decisions.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, filename, text):
        path = self.decisions / filename
        path.write_text(text, encoding="utf-8")
        return path

    def test_only_valid_committed_decisions_supersede(self):
        old_id = "adr-20261101-001"
        new_id = "adr-20261102-001"
        self.write("old.md", _adr(old_id))
        self.write("new.md", _adr(new_id, supersedes=f"[{old_id}]"))
        self.write("rejected.md", _adr("adr-20261103-001", status="rejected",
                                        supersedes=f"[{old_id}]"))
        rejected_old_id = "adr-20261103-003"
        self.write("rejected-old.md", _adr(rejected_old_id, status="rejected"))
        self.write("replacement-of-rejected.md", _adr("adr-20261103-004",
                                                       supersedes=f"[{rejected_old_id}]"))
        self.write("project.md", _adr("adr-20261104-001", kind="project",
                                      supersedes=f"[{old_id}]"))
        self.write("cross-chain.md", _adr("adr-20261103-002", supersedes=f"[{old_id}]",
                                           chain="different-chain"))
        self.write("bad-id.md", _adr("not-an-adr", supersedes=f"[{old_id}]"))
        self.write("README.md", _adr("adr-20261105-001", supersedes=f"[{old_id}]"))
        self.write("adr-EXAMPLE.md", _adr("adr-20261106-001", supersedes=f"[{old_id}]"))
        malformed = self.write("legacy-no-id.md", _adr("invalid-id"))
        malformed.write_text("\ufeff" + malformed.read_text(encoding="utf-8"), encoding="utf-8")
        incomplete = self.write("legacy-incomplete-frontmatter.md", _adr("adr-20261107-001"))
        incomplete.write_text(incomplete.read_text(encoding="utf-8").replace(
            "---\n## Context", "## Context"), encoding="utf-8")
        self.write("quoted-hash.md", _adr("adr-20261108-001").replace(
            "description: Decision adr-20261108-001", 'description: "Fix C# step #1"'))
        self.write("plain-apostrophe.md", _adr("adr-20261109-001").replace(
            "description: Decision adr-20261109-001", "description: Don't refetch  # note"))
        self.write("legacy-no-delimiters.md",
                   "type: decision\nid: adr-20261110-001\nchain: example\n"
                   "status: active\nname: legacy-no-delimiters\n")

        records = adr_index.load_decisions(str(self.memory))
        mapping = adr_index.superseded_by(records)

        self.assertEqual([new_id], [item["id"] for item in mapping[old_id]])
        self.assertNotIn(rejected_old_id, mapping)
        old = next(record for record in records if record["id"] == old_id)
        note = adr_index.superseded_note(old, mapping)
        self.assertIn(f"[{new_id}](decisions/new.md)", note)
        self.assertEqual("", adr_index.superseded_note(mapping[old_id][0], mapping))
        self.assertTrue(any(record["id"] == "" for record in records),
                        "malformed legacy IDs should remain visible to reflection")
        self.assertTrue(any(record["id"] == "adr-20261107-001" for record in records),
                        "an incomplete delimiter must not hide already-read fields")
        self.assertEqual("Fix C# step #1", next(
            record["description"] for record in records if record["id"] == "adr-20261108-001"))
        self.assertEqual("Don't refetch", next(
            record["description"] for record in records if record["id"] == "adr-20261109-001"))
        self.assertTrue(any(record["id"] == "adr-20261110-001" for record in records),
                        "legacy metadata without delimiters should remain visible")

    def test_duplicate_ids_do_not_create_nondeterministic_supersession(self):
        old_id = "adr-20261119-001"
        self.write("old.md", _adr(old_id, chain="chain-a"))
        self.write("duplicate.md", _adr(old_id, chain="chain-b"))
        self.write("new.md", _adr("adr-20261120-001", chain="chain-a",
                                  supersedes=f"[{old_id}]"))

        mapping = adr_index.superseded_by(adr_index.load_decisions(str(self.memory)))

        self.assertNotIn(old_id, mapping)

    def test_symlinked_adr_files_are_not_followed(self):
        outside = self.root / "outside.md"
        outside.write_text(_adr("adr-20261107-001"), encoding="utf-8")
        (self.decisions / "linked.md").symlink_to(outside)

        self.assertEqual([], adr_index.load_decisions(str(self.memory)))

    def test_directory_symlink_outside_memory_is_ignored(self):
        outside = self.root / "outside-decisions"
        outside.mkdir()
        (outside / "outside.md").write_text(_adr("adr-20261108-001"), encoding="utf-8")
        (self.memory / "decisions").rmdir()
        (self.memory / "decisions").symlink_to(outside)

        self.assertEqual([], adr_index.load_decisions(str(self.memory)))


class HookInjectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = pathlib.Path(self.tmp.name)
        self.memory = self.project / ".claude" / "memory"
        self.decisions = self.memory / "decisions"
        self.decisions.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, memory_path, hook=HOOK):
        memory_paths = memory_path if isinstance(memory_path, list) else [memory_path]
        (self.memory / "routes.json").write_text(
            json.dumps({"rules": [{"glob": "*.py", "memory": memory_paths}]}),
            encoding="utf-8",
        )
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Edit",
                   "tool_input": {"file_path": "/repo/app.py", "new_string": "x"}}
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.project))
        proc = subprocess.run(["python3", str(hook)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env, cwd=self.project)
        self.assertEqual(0, proc.returncode, proc.stderr)
        if not proc.stdout.strip():
            return ""
        return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_superseded_adr_injection_identifies_replacement(self):
        old_id = "adr-20261110-001"
        new_id = "adr-20261111-001"
        (self.decisions / "old.md").write_text(_adr(old_id), encoding="utf-8")
        (self.decisions / "new.md").write_text(
            _adr(new_id, supersedes=f"[{old_id}]"), encoding="utf-8")

        injected = self.run_hook("decisions/old.md")

        self.assertIn("[superseded]", injected)
        self.assertIn(f"[{new_id}](decisions/new.md)", injected)
        self.assertIn("Context text.", injected)

    def test_normalized_route_path_still_gets_superseded_note(self):
        old_id = "adr-20261113-001"
        new_id = "adr-20261114-001"
        (self.decisions / "old.md").write_text(_adr(old_id), encoding="utf-8")
        (self.decisions / "new.md").write_text(
            _adr(new_id, supersedes=f"[{old_id}]"), encoding="utf-8")

        injected = self.run_hook("./decisions//old.md")

        self.assertIn(f"[{new_id}](decisions/new.md)", injected)

    def test_status_note_is_omitted_when_it_will_not_fit_budget(self):
        old_id = "adr-20261115-001"
        new_id = "adr-20261116-001"
        (self.decisions / "old.md").write_text(_adr(old_id), encoding="utf-8")
        (self.decisions / "new.md").write_text(
            _adr(new_id, supersedes=f"[{old_id}]"), encoding="utf-8")
        (self.memory / "filler.md").write_text(
            "x" * (memory_search.MAX_INJECT_CHARS - 100), encoding="utf-8")
        injected = self.run_hook(["filler.md", "decisions/old.md"])

        self.assertNotIn("[superseded]", injected)
        self.assertIn("[omitted: total injection budget", injected)

    def test_both_built_adapters_can_import_the_shared_helper(self):
        old_id = "adr-20261117-001"
        new_id = "adr-20261118-001"
        (self.decisions / "old.md").write_text(_adr(old_id), encoding="utf-8")
        (self.decisions / "new.md").write_text(
            _adr(new_id, supersedes=f"[{old_id}]"), encoding="utf-8")
        for adapter in ("harness", "codex"):
            hook = ROOT / "plugins" / adapter / "hooks" / "memory-search.py"
            injected = self.run_hook("decisions/old.md", hook=hook)
            self.assertIn(f"[{new_id}](decisions/new.md)", injected, adapter)

    def test_active_adr_and_non_adr_memory_are_not_marked(self):
        active_id = "adr-20261112-001"
        (self.decisions / "active.md").write_text(_adr(active_id), encoding="utf-8")
        active = self.run_hook("decisions/active.md")
        self.assertNotIn("[superseded]", active)

        notes = self.memory / "notes.md"
        notes.write_text("No supersession metadata here.", encoding="utf-8")
        regular = self.run_hook("notes.md")
        self.assertNotIn("[superseded]", regular)


class ReflectionIndexTest(unittest.TestCase):
    def test_rejected_adr_cannot_supersede_an_active_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            decisions = pathlib.Path(tmp) / ".claude" / "memory" / "decisions"
            decisions.mkdir(parents=True)
            old_id = "adr-20250103-001"
            (decisions / "old.md").write_text(_adr(old_id), encoding="utf-8")
            (decisions / "rejected.md").write_text(
                _adr("adr-20250104-001", status="rejected", supersedes=f"[{old_id}]"),
                encoding="utf-8")

            result = reflect._decisions_index(tmp)

            self.assertIn(f"id={old_id} |", result)
            self.assertNotIn(f"id={old_id} (superseded", result)

    def test_replacement_outside_recent_cap_still_marks_visible_old_adr(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = pathlib.Path(tmp) / ".claude" / "memory"
            decisions = memory / "decisions"
            decisions.mkdir(parents=True)
            old_id = "adr-20250101-001"
            new_id = "adr-20250102-001"
            old = decisions / "old.md"
            old.write_text(_adr(old_id), encoding="utf-8")
            new = decisions / "new.md"
            new.write_text(_adr(new_id, supersedes=f"[{old_id}]"), encoding="utf-8")
            now = time.time()
            os.utime(old, (now - 200, now - 200))
            os.utime(new, (now - 300, now - 300))
            for i in range(49):
                path = decisions / f"filler-{i}.md"
                path.write_text(_adr(f"adr-202502{i + 1:02d}-001"), encoding="utf-8")
                stamp = now - 100 + i
                os.utime(path, (stamp, stamp))

            result = reflect._decisions_index(tmp)

            self.assertIn(f"id={old_id} (superseded by {new_id})", result)
            self.assertNotIn(f"id={new_id}", result)


class GuidanceTest(unittest.TestCase):
    def test_promotion_guidance_and_template_define_index_marker(self):
        skill = (ROOT / "core/skills/memory-update/SKILL.md").read_text(encoding="utf-8")
        template = (ROOT / "project-template/.claude/memory/INDEX.md").read_text(
            encoding="utf-8")
        self.assertIn("superseded by <new-id>", skill)
        self.assertIn("superseded by <new-id>", template)
        self.assertIn("frontmatter is authoritative", skill)
        self.assertIn("active ADR in the same chain", skill)
        self.assertIn("active ADR in the same chain", template)

    def test_release_version_matches_manifests_and_both_readmes(self):
        codex = json.loads((ROOT / "plugins/codex/.codex-plugin/plugin.json").read_text())
        claude = json.loads((ROOT / "plugins/harness/.claude-plugin/plugin.json").read_text())
        version = codex["version"]
        self.assertEqual(version, claude["version"])
        self.assertIn(f"Plugin version: `{version}`", (ROOT / "README.md").read_text())
        self.assertIn(f"플러그인 버전: `{version}`", (ROOT / "README.ko.md").read_text())
        self.assertIn(f"## {version}", (ROOT / "docs/release.md").read_text())


if __name__ == "__main__":
    unittest.main()
