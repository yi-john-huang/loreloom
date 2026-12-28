"""Random work on two computers, with stops at any step. Four rules always hold.

1. No text of a person is lost.
2. No text that a person did not commit, or dropped, is on the remote.
3. No old version of a record comes back on the remote, unless a person chose it.
4. After each decision is made, both computers have the same records.

Each text has its own ID in the title: T for a command, E for an edit of a person. Run
more sequences with LORELOOM_RANDOM_SEEDS=1000 (the number) and LORELOOM_RANDOM_FIRST.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import re
import signal
import subprocess
import sys
import traceback
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from scripts import publish

from tests.test_publish import PlanCase, record, run_record
from tests.vault_fixtures import git, write

# The setup of a test removes these variables, so they are read here.
FIRST_SEED = int(os.environ.get("LORELOOM_RANDOM_FIRST", "0"))
SEEDS = int(os.environ.get("LORELOOM_RANDOM_SEEDS", "4"))
RUN = "bots/demo-bot/1.md"  # Its versions differ only in who works on it.
NAMES = [*(f"projects/notes/{letter}.md" for letter in "abc"), RUN]
ID_RE = re.compile(r"(?:title|picked_up_by): ([TE]\d+)")
FILE_STEPS = ("rename", "link", "symlink", "replace", "unlink")
ACTIONS = (
    ["write"] * 4 + ["change"] * 3 + ["edit"] * 3 + ["commit"] * 2 + ["sync"] * 2
    + ["stage", "delete", "undo", "keep", "offline", "online"] + ["open_commit"] * 2)


def text_id(text: str | None) -> str | None:
    found = ID_RE.search(text or "")
    return found[1] if found else None


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class RandomTests(PlanCase):
    links = True  # The file system has hard and symbolic links.

    def test_random_work(self) -> None:
        done = 0
        for seed in range(FIRST_SEED, FIRST_SEED + SEEDS):
            for links, line_ends in ((True, False), (False, False), (True, True)):
                with self.subTest(seed=seed, links=links, line_ends=line_ends):
                    self.doCleanups()
                    self.setUp()
                    self.links = links
                    self.work_through(seed, line_ends)
                    done += 1
        if SEEDS != 4:  # Say it, so that nobody trusts a run that did not happen.
            print(f"{done} random sequences passed", file=sys.__stderr__)

    def work_through(self, seed: int, line_ends: bool) -> None:
        self.random = random.Random(seed)
        self.number = 0
        self.vaults = [self.vault, self.other]
        self.offline = {self.vault: False, self.other: False}
        self.committed: set[str] = set()  # Texts that may leave the computer.
        self.chosen: set[str | None] = set()  # Old texts that a person decided to keep.
        self.commit_ends: tuple[int, Callable[[], None]] | None = None
        self.dropped = ""  # The record that the last command dropped.
        self.kept: set[tuple[Path, str]] = set()  # Texts of a person that must exist.
        self.published_texts: dict[str, list[str | None]] = {name: [] for name in NAMES}
        self.quiet = False
        self.steps: list[str] = []
        if line_ends:
            for vault in self.vaults:
                git(vault, "config", "core.autocrlf", "true")
        for _ in range(22):
            vault, action = self.random.choice(self.vaults), self.random.choice(ACTIONS)
            self.steps.append(f"{action} on {vault.name}")
            getattr(self, f"do_{action}")(vault)
            self.check_rules()
        self.quiet = True
        self.settle()

    # --- What a person does --------------------------------------------------------------

    def new(self, kind: str, name: str) -> str:
        self.number += 1
        identity = f"{kind}{self.number}"
        if name == RUN:
            return run_record(status="picked-up", extra=f"picked_up_by: {identity}\n")
        return record(identity)

    def read(self, vault: Path, name: str) -> str | None:
        path = vault / "Handoffs" / name
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def git(self, vault: Path, *arguments: str) -> str:
        """Run git as a person does. An error is normal, for example with nothing to do."""
        return subprocess.run(
            ["git", "-C", str(vault / "Handoffs"), *arguments],
            capture_output=True, encoding="utf-8", env=self.environment).stdout

    def do_edit(self, vault: Path) -> None:
        self.edit(vault, self.random.choice(NAMES))

    def edit(self, vault: Path, name: str) -> None:
        text = self.new("E", name)
        self.kept.discard((vault, text_id(self.read(vault, name)) or ""))
        write(vault / "Handoffs", name, text)
        self.kept.add((vault, text_id(text) or ""))

    def do_delete(self, vault: Path) -> None:
        name = self.random.choice(NAMES)
        self.kept.discard((vault, text_id(self.read(vault, name)) or ""))
        (vault / "Handoffs" / name).unlink(missing_ok=True)

    def do_stage(self, vault: Path) -> None:
        self.git(vault, "add", "--", self.random.choice(NAMES))

    def do_commit(self, vault: Path) -> None:
        # Git tells the person to remove a lock whose command crashed.
        (vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        if self.random.random() < 0.6:
            self.git(vault, "add", "--all", "--", self.random.choice(NAMES))
        self.commit_as_person(vault)

    def commit_as_person(self, vault: Path, *arguments: str) -> None:
        before = self.git(vault, "rev-parse", "HEAD").strip()
        self.git(vault, "commit", "--quiet", "--message", "by hand", *arguments)
        self.note_commit(vault, before)

    def do_open_commit(self, vault: Path) -> None:
        """Leave the editor of `git commit` open while a command runs."""
        self.prepare(vault)
        # Git tells the person to remove a lock whose command crashed.
        (vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        actions, held = ("sync", "keep", "write", "change"), self.held(vault)
        if held:  # The person works on a record that waits, and then drops the work.
            self.edit(vault, held[0])
            self.git(vault, "add", "--", held[0])
            actions = ("keep",)
        elif self.random.random() < 0.6:
            self.git(vault, "add", "--all", "--", self.random.choice(NAMES))
        folder = self.root / "editor"
        for name in ("started", "go", "ended"):
            (folder / name).unlink(missing_ok=True)
        editor = write(folder, "editor", (
            f'#!/bin/sh\ntouch "{folder}/started"\n'
            f'while [ ! -e "{folder}/go" ]; do sleep 0.01; done\necho open > "$1"\n'))
        editor.chmod(0o755)
        before = self.git(vault, "rev-parse", "HEAD").strip()
        whole = ["--all"] if self.random.random() < 0.3 else []
        with subprocess.Popen(
            ["sh", "-c", 'git -C "$1" commit $2; touch "$3"', "sh", str(vault / "Handoffs"),
             *(whole or [""]), str(folder / "ended")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=self.environment | {"GIT_EDITOR": str(editor)},
        ) as commit:
            while commit.poll() is None and not (folder / "started").exists():
                publish.time.sleep(0.01)
            action = self.random.choice(actions)
            self.steps[-1] += f" {whole}, and {action}"
            self.dropped = ""

            def end() -> None:
                (folder / "go").touch()
                while not (folder / "ended").exists():
                    publish.time.sleep(0.005)

            if self.random.random() < 0.6:  # The editor is closed while the command works.
                self.commit_ends = (self.random.randrange(1, 30), end)
                self.steps[-1] += f" (the commit ends at step {self.commit_ends[0]})"
            try:
                with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
                    getattr(self, f"do_{action}")(vault)
            finally:
                self.commit_ends = None
                (folder / "go").touch()
        self.note_commit(vault, before, self.dropped)

    def note_commit(self, vault: Path, before: str, dropped: str = "") -> None:
        for name in self.git(vault, "diff", "--name-only", before, "HEAD").split():
            if name != dropped:
                self.committed.add(text_id(self.git(vault, "show", f"HEAD:{name}")) or "")

    def prepare(self, vault: Path) -> None:
        """Make a conflict, or stop a command that takes a newer version, or do nothing."""
        kind, name = self.random.choice(("", "conflict", "stop")), self.random.choice(NAMES)
        (other,) = set(self.vaults) - {vault}
        self.steps[-1] += f" after {kind or 'nothing'} on {name}"
        if not kind:
            return
        offline = self.offline.copy()
        self.offline = {vault: kind == "conflict", other: False}
        if kind == "conflict":
            self.do_change(vault, name)
        self.do_change(other, name)
        self.offline[vault] = False
        self.run_command(vault, self.sync, self.random.randrange(4, 25) if kind == "stop" else 0)
        self.offline = offline

    def do_undo(self, vault: Path) -> None:
        """Undo the commits that are not pushed, as the guide shows."""
        base = self.git(vault, "merge-base", "HEAD", "origin/handoffs").strip()
        self.git(vault, "reset", "--quiet", "--soft", base)

    def do_offline(self, vault: Path) -> None:
        self.offline[vault] = True

    def do_online(self, vault: Path) -> None:
        self.offline[vault] = False

    # --- What a command does --------------------------------------------------------------

    def do_write(self, vault: Path) -> None:
        name = self.random.choice(NAMES)
        text = self.new("T", name)
        self.committed.add(text_id(text) or "")

        def write_new(engine: publish.Engine) -> None:
            if name not in engine.held and not engine.exists(name):
                engine.save(name, text, expected=None)
                engine.publish([name], "write")

        self.run_command(vault, write_new)

    def do_change(self, vault: Path, name: str = "") -> None:
        name = name or self.random.choice(NAMES)
        text = self.new("T", name)
        self.committed.add(text_id(text) or "")

        def change(engine: publish.Engine) -> None:
            if engine.busy:
                return  # The command refuses it, because another Git works.
            plan = None
            if engine.fetch() is None and not engine.is_stopped():
                plan = engine.plan()
            held = plan.held if plan else engine.held
            here = engine.text(name)
            arrives = plan is not None and engine.arrives(name, plan)
            known = engine.has_version(name, here)
            if name in held or engine.own_text(name, plan) is None or arrives and not known:
                return
            if here is None and not arrives:
                return
            new = text if arrives or known else here.decode() + "\nchanged\n"
            if engine.save(name, new, expected=here, own=text, plan=plan):
                engine.publish([name], "change")

        self.run_command(vault, change)

    def sync(self, engine: publish.Engine, side: str = "", name: str = "") -> None:
        decision = {side: [name]} if side else {}
        if engine.fetch() is None and not engine.resolve(
            decision.get("mine", []), decision.get("remote", [])
        ):
            engine.publish([], "sync")

    def do_sync(self, vault: Path) -> None:
        self.run_command(vault, self.sync)

    def do_keep(self, vault: Path) -> None:
        side = self.random.choice(("mine", "remote"))
        held = self.held(vault)
        if side == "mine" and held:
            self.chosen.add(text_id(self.read(vault, held[0])))

        def keep(engine: publish.Engine) -> None:
            if engine.held:
                self.sync(engine, side, sorted(engine.held)[0])

        self.run_command(vault, keep)
        if side == "remote" and held and held[0] not in self.held(vault):
            self.dropped = held[0]

    def held(self, vault: Path) -> list[str]:
        path = vault / ".git/loreloom/state.json"
        return sorted(json.loads(path.read_text("utf-8"))["held"]) if path.exists() else []

    def run_command(
        self, vault: Path, action: Callable[[publish.Engine], None], stop_at: int | None = None
    ) -> None:
        """Run it. Sometimes it is killed, and sometimes an editor saves in the middle."""
        killed_at = self.random.randrange(1, 45) if self.random.random() < 0.35 else 0
        edited = self.random.choice(NAMES) if self.random.random() < 0.25 else ""
        if self.quiet or stop_at is not None:
            killed_at, edited = stop_at or 0, ""
        text, mark = self.new("E", edited), self.root / "edited"
        if killed_at or edited:
            self.steps[-1] += f" (killed at step {killed_at}, an editor saves {edited or '-'})"
        count = 0

        def step() -> None:
            nonlocal count
            count += 1
            if self.commit_ends and count == self.commit_ends[0]:
                self.commit_ends[1]()
            if count == killed_at:
                os.kill(os.getpid(), signal.SIGKILL)

        def file_step(name: str, real: Callable) -> Callable:
            def call(source, *arguments, **options):
                if name in ("link", "symlink") and not self.links:
                    raise OSError(95, "Not supported")
                path = vault / "Handoffs" / edited
                is_now = name == "rename" and edited and Path(source) == path
                if is_now and not mark.exists() and path.parent.is_dir():
                    mark.write_text(text_id(self.read(vault, edited)) or "", encoding="utf-8")
                    path.write_text(text, encoding="utf-8")
                result = real(source, *arguments, **options)
                step()
                return result
            return call

        def git_step(*arguments, _real=publish._change_git, **options):
            result = _real(*arguments, **options)
            step()
            return result

        def run() -> None:
            ssh = "false" if self.offline[vault] else self.environment["GIT_SSH_COMMAND"]
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": ssh}))
                for name in FILE_STEPS:
                    stack.enter_context(
                        mock.patch.object(os, name, file_step(name, getattr(os, name))))
                stack.enter_context(mock.patch.object(publish, "_change_git", git_step))
                with contextlib.suppress(publish.vaultlib.ToolError), self.engine(vault) as engine:
                    action(engine)

        if killed_at:
            child = os.fork()
            if not child:
                try:
                    run()
                except BaseException:
                    traceback.print_exc(file=sys.__stderr__)
                    os._exit(3)
                os._exit(0)
            self.assertIn(os.waitpid(child, 0)[1], (0, signal.SIGKILL), self.steps)
        else:
            run()
        if mark.exists():
            self.kept.discard((vault, mark.read_text(encoding="utf-8")))
            self.kept.add((vault, text_id(text) or ""))
            mark.unlink()

    # --- The rules -------------------------------------------------------------------------

    def check_rules(self) -> None:
        there = git(self.remote, "ls-tree", "-r", "--name-only", "handoffs").splitlines()
        for name, seen in self.published_texts.items():
            now = git(self.remote, "show", f"handoffs:{name}") if name in there else None
            if not seen or seen[-1] != now:
                self.assertTrue(
                    now is None or now not in seen or text_id(now) in self.chosen,
                    (name, text_id(now), self.steps))
                seen.append(now)
        history = set(ID_RE.findall(git(self.remote, "log", "-p", "-m", "--format=", "handoffs")))
        self.assertLessEqual(history, self.committed, self.steps)
        for vault in self.vaults:
            wanted = {identity for place, identity in self.kept if place == vault}
            if wanted:
                self.assertLessEqual(wanted, self.all_ids(vault), (vault.name, self.steps))

    def all_ids(self, vault: Path) -> set[str]:
        """Return the ID of each text that this computer or the remote still has."""
        texts = [
            path.read_text(encoding="utf-8", errors="replace")
            for folder in (vault / "Handoffs", vault / ".git/loreloom")
            for path in folder.rglob("*") if path.is_file()]
        texts += [self.git(vault, "show", f":{name}") for name in NAMES]
        texts.append(self.git(vault, "log", "--all", "-p", "-m", "--format="))
        texts.append(git(self.remote, "log", "-p", "--format=", "handoffs"))
        return set(ID_RE.findall("\n".join(texts)))

    def settle(self) -> None:
        """Make every decision, until both computers have nothing left to do."""
        self.offline = dict.fromkeys(self.vaults, False)
        for _ in range(8):
            busy = False
            for vault in self.vaults:
                self.steps.append(f"last sync on {vault.name}")
                self.do_sync(vault)
                self.check_rules()
                with self.engine(vault) as engine:
                    held = sorted(engine.held)
                    edited = [name for name in engine.changed_files()
                              if name not in held and engine.is_edited(name)]
                for name in held:
                    side = self.random.choice(("mine", "remote"))
                    if self.read(vault, name) is None:
                        side = "remote"
                    if side == "mine":
                        self.chosen.add(text_id(self.read(vault, name)))
                        self.git(vault, "add", "--", name)
                        self.commit_as_person(vault, "--", name)
                    self.steps.append(f"keep {side} {name} on {vault.name}")
                    self.run_command(vault, lambda engine: self.sync(engine, side, name))
                    self.check_rules()
                for name in edited:
                    self.steps.append(f"share {name} on {vault.name}")
                    self.git(vault, "add", "--all", "--", name)
                    self.commit_as_person(vault)
                busy = busy or bool(held or edited)
            if not busy:
                break
        else:
            self.fail(f"it never becomes quiet: {self.steps}")
        self.steps.append("the last sync")
        self.do_sync(self.vaults[0])
        states = [
            (self.git(vault, "rev-parse", "HEAD^{tree}"), self.git(vault, "status", "--porcelain"))
            for vault in self.vaults]
        self.assertEqual(states[0], states[1], self.steps)
        self.assertEqual(states[0][1], "", self.steps)
        for vault in self.vaults:
            state = json.loads((vault / ".git/loreloom/state.json").read_text(encoding="utf-8"))
            self.assertEqual((state["held"], state["write"], state["move"]), ({}, None, None))


if __name__ == "__main__":
    unittest.main()
