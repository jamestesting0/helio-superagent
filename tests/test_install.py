"""Offline tests of the installer's filesystem and startup prerequisites."""

from __future__ import annotations
import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH

import json
import io
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
import shlex
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts/install.py"


class PayloadTests(unittest.TestCase):
    def test_rendered_startup_profiles_fit_the_runtime_prompt_budget(self):
        payload = runpy.run_path(str(ROOT / "scripts/helio_payload.py"))
        values = payload["values"](Path("/home/helio-agent"), "/home/helio-agent/PythonProjects/elo-bot")
        for profile in ("owner", "isolated"):
            with self.subTest(profile=profile):
                documents = payload["documents"](profile, values)
                self.assertLess(sum(len(documents[name].decode()) for name in ("setup-prompt.md", "work-policy.md")), 32000)

    def test_every_intake_source_file_is_installed(self):
        # Every runtime file in discord-inbound ships and has complete relative import closure;
        # test suites and fixtures remain in the source repository instead of runtime homes.
        source = ROOT / "discord-inbound"
        payload = runpy.run_path(str(ROOT / "scripts/helio_payload.py"))
        installed = set(payload["INBOUND_FILES"])
        def is_test_or_fixture(rel: Path) -> bool:
            return (rel.name.endswith(".test.ts") or rel.name == "bunfig.toml"
                    or "tests" in rel.parts or "fixtures" in rel.parts)
        runtime_files = {str(path.relative_to(source)) for path in source.rglob("*")
                         if path.is_file() and "node_modules" not in path.parts and path.name != "AGENTS.md"
                         and "private" not in path.relative_to(source).parts
                         and not is_test_or_fixture(path.relative_to(source))}
        self.assertEqual(sorted(runtime_files - installed), [])
        self.assertEqual([name for name in installed if is_test_or_fixture(Path(name))], [])
        self.assertEqual([name for name in payload["HELPERS"] if name.endswith(".test.ts")], [])
        import_re = re.compile(r"""(?:from|import\s*\()\s*["'](\.[^"']+)["']""")
        missing_imports = []
        for rel in sorted(installed):
            if not rel.endswith(".ts"):
                continue
            file_path = source / rel
            for target in import_re.findall(file_path.read_text()):
                resolved = (file_path.parent / target).resolve()
                if resolved.is_relative_to(source.resolve()):
                    rel_target = str(resolved.relative_to(source.resolve()))
                    if rel_target not in installed:
                        missing_imports.append((rel, rel_target))
        self.assertEqual(missing_imports, [])

    def test_renderer_fonts_ship_only_as_the_complete_set_the_renderer_loads(self):
        # A partial set would render some weights in a fallback face; a renamed font would refuse every render.
        payload = runpy.run_path(str(ROOT / "scripts/helio_payload.py"))
        fonts = payload["VISUAL_FONTS"]
        render = (ROOT / "discord-inbound/visuals/render.ts").read_text()
        loaded = re.search(r"export const FONTS = \[([^\]]*)\]", render).group(1)
        self.assertEqual(sorted(f"visuals/private/fonts/{name}.woff2" for name in re.findall(r'"([^"]+)"', loaded)),
                         sorted(fonts))
        with tempfile.TemporaryDirectory() as temporary:
            inbound = Path(temporary)
            for name in fonts[:-1]:
                (inbound / name).parent.mkdir(parents=True, exist_ok=True)
                (inbound / name).write_bytes(b"wOF2")
            self.assertEqual(payload["visual_fonts"](inbound), ())
            (inbound / fonts[-1]).write_bytes(b"wOF2")
            self.assertEqual(payload["visual_fonts"](inbound), fonts)

    def test_discord_font_files_and_captures_are_never_tracked(self):
        # Both repositories are public; Discord's files may only reach GitHub as rendered images.
        private = "discord-inbound/visuals/private/fonts/gg-sans-400.woff2"
        ignored = subprocess.run(["git", "check-ignore", "-q", private], cwd=ROOT)
        tracked = subprocess.run(["git", "ls-files", "discord-inbound/visuals/private"], cwd=ROOT,
                                 capture_output=True, text=True, check=True).stdout
        self.assertEqual((ignored.returncode, tracked), (0, ""))


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve() / 'home "quoted"'
        self.home.mkdir()

    def run_installer(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(INSTALLER), "--home", str(self.home), *args],
            capture_output=True, text=True, check=False,
            env={"HOME": str(self.home), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_existing_project_preserves_agents_and_uses_selected_path(self) -> None:
        project = self.home / "chosen-project"
        project.mkdir()
        (project / "AGENTS.md").write_text("existing instructions")
        result = self.run_installer("--project", str(project), "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((project / "AGENTS.md").read_text(), "existing instructions")
        config = json.loads((self.home / ".dori/elobot/config.json").read_text())
        self.assertEqual(config["defaultCwd"], str(project))
        self.assertTrue((project / ".omo/omo.jsonc").exists())

    def test_dry_run_never_creates_destination(self) -> None:
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertIn("PLAN ", result.stdout)

    def test_clean_install_is_portable_and_excludes_private_state(self) -> None:
        result = self.run_installer("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        elobot = self.home / ".dori/elobot"
        config = json.loads((elobot / "config.json").read_text())
        self.assertIn(f"DORI_CONFIG={elobot / 'config.json'}", config["agentCommand"])
        self.assertEqual(config["hooks"]["threadReply"][1], str(elobot / "thread-target.ts"))
        skill = elobot / "skills/karpathy-guidelines"
        self.assertIn(str(skill), config["agentCommand"])
        self.assertEqual((skill / "SKILL.md").read_bytes(),
                         (ROOT / "agent/skills/karpathy-guidelines/SKILL.md").read_bytes())
        self.assertTrue((elobot / "vendor/dori-mode/scripts/src/messenger/discord.ts").is_file())
        self.assertEqual(
            (elobot / "vendor/dori-mode/LICENSE").read_bytes(),
            (ROOT / "vendor/dori-mode/LICENSE").read_bytes(),
        )
        self.assertTrue((self.home / ".dori/discord-inbound/inbound.ts").is_file())
        for name in runpy.run_path(str(INSTALLER))["INBOUND_FILES"]:
            self.assertEqual((self.home / ".dori/discord-inbound" / name).read_bytes(),
                             (ROOT / "discord-inbound" / name).read_bytes())
        for name in ("discord-qa-workflow.md", "beta-maintenance-workflow.md", "oracle-restart-workflow.md"):
            self.assertEqual(os.readlink(elobot / name), f"docs/{name}")
            self.assertEqual((elobot / name).read_bytes(), (elobot / "docs" / name).read_bytes())
        self.assertEqual((self.home / "PythonProjects/elo-bot/.omo/omo.jsonc").read_bytes(),
                         (ROOT / "omo/omo.jsonc").read_bytes())
        self.assertFalse((elobot / "GUIDE.md").exists())
        self.assertNotIn(b"{{", (elobot / "setup-prompt.md").read_bytes() + (elobot / "work-policy.md").read_bytes())
        manifest = json.loads((elobot / ".sync-manifest.json").read_text())
        self.assertEqual(manifest["_profile"], "isolated")
        self.assertEqual(stat.S_IMODE((elobot / ".sync-manifest.json").stat().st_mode), 0o600)
        for name in ("start", "inbound", "ack", "context"):
            self.assertEqual(stat.S_IMODE((elobot / name).stat().st_mode), 0o700)
        self.assertFalse((elobot / "project-docs").exists())
        for directory in (self.home / ".dori", elobot, elobot / "docs",
                          self.home / "PythonProjects/elo-bot/.omo"):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertFalse((elobot / "env").exists())
        self.assertFalse((elobot / "state").exists())
        self.assertFalse((self.home / ".dori/discord-inbound/node_modules").exists())
        self.assertEqual((elobot / "helio-sessions.py").read_bytes(),
                         (ROOT / "agent/helpers/helio-sessions.py").read_bytes())

    def test_collision_refuses_all_writes_and_preserves_existing_file(self) -> None:
        existing = self.home / "PythonProjects/elo-bot/.omo/omo.jsonc"
        existing.parent.mkdir(parents=True)
        existing.write_text("existing")
        result = self.run_installer("--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(existing.read_text(), "existing")
        self.assertFalse((self.home / ".dori").exists())

    def test_existing_payload_refuses_install_without_overwriting_credentials(self) -> None:
        base = self.home / ".dori/elobot"
        base.mkdir(parents=True)
        for payload in ("helio-sessions.py", "start"):
            with self.subTest(payload=payload):
                originals = {payload: "local payload", "env": "private credentials",
                             "trusted-users": "123", "report-channels": "456", "release-approvers": "789"}
                for name, content in originals.items():
                    (base / name).write_text(content)

                result = self.run_installer("--apply")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(payload, result.stderr)
                self.assertEqual({p.name: p.read_text() for p in base.iterdir()}, originals)
                (base / payload).unlink()

    def test_installed_wrappers_load_current_policy_after_private_environment(self) -> None:
        project = self.home / "project"
        project.mkdir()
        settings = self.home / ".config/helio/helio.env"
        settings.parent.mkdir(parents=True)
        example = (ROOT / "helio.env.example").read_text()
        filled = {"DORI_DISCORD_TOKEN": "private-token", "BOT_BETA_TOKEN": "beta", "COC_API_PASSWORD": "coc",
                  "HELPER_API_KEY": "helper", "HELIO_BETA_MONGO_URL": "mongodb://beta",
                  "HELIO_PROJECT": str(project), "HELIO_TRUSTED_USERS": "11111,22222",
                  "HELIO_REPORT_CHANNELS": "33333"}
        settings.write_text("\n".join(
            f"{line.split('=', 1)[0]}={filled[line.split('=', 1)[0]]}" if line.split("=", 1)[0] in filled else line
            for line in example.splitlines()) + "\n")
        settings.chmod(0o600)
        result = self.run_installer("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        base = self.home / ".dori/elobot"
        self.assertEqual(json.loads((base / "config.json").read_text())["defaultCwd"], str(project))
        for name in ("env", "beta.env", "beta-mongo.env"):
            self.assertEqual(stat.S_IMODE((base / name).stat().st_mode), 0o600)
        self.assertNotIn(b"private-token", (base / "beta.env").read_bytes())
        (base / "browser-env").write_text("")
        binaries = self.home / ".bun/bin"
        binaries.mkdir(parents=True)
        # Observe the exported process boundary without launching Discord or OmO.
        probe = (
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "if Path(sys.argv[0]).name == 'python3' and sys.argv[1].endswith('knowledge-setup.py'):\n"
            "    sys.exit(0)\n"
            "if Path(sys.argv[0]).name == 'python3' and sys.argv[1].endswith('helio-sessions.py'):\n"
            "    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
            "if Path(sys.argv[0]).name == 'omo':\n"
            "    if '--session-id' in sys.argv:\n"
            "        sid = sys.argv[sys.argv.index('--session-id') + 1]\n"
            "        root = Path.home() / '.omo/agent/sessions/project'\n"
            "        root.mkdir(parents=True)\n"
            "        (root / f'lead_{sid}.jsonl').write_text(json.dumps({'type': 'session', 'id': sid, 'cwd': os.environ['HELIO_PROJECT']}) + '\\n')\n"
            "    else:\n"
            "        session = Path(sys.argv[sys.argv.index('--session') + 1])\n"
            "        assert json.loads(session.read_text())['cwd'] == os.environ['HELIO_PROJECT']\n"
            "print(json.dumps({k: v for k, v in os.environ.items() if k.startswith('DORI_DISCORD_')}))\n"
        )
        for name in ("bun", "omo", "python3"):
            executable = binaries / name
            executable.write_text(probe)
            executable.chmod(0o700)
        environment = {"HOME": str(self.home), "PATH": f"{binaries}:{os.defpath}",
                       "HERDR_PANE_ID": "test-pane"}
        commands = [[str(base / name)] for name in ("inbound", "context", "ack")]
        commands += [[str(base / "start"), mode] for mode in ("start", "resume")]
        commands += [[str(ROOT / "scripts/helio-wsl"), "question", "list"]]
        (self.home / ".dori/elobot/channel-policy.env").write_text("export DORI_DISCORD_ALLOWED=retired\n")
        for command in commands:
            with self.subTest(command=command):
                result = subprocess.run(["bash", *command], capture_output=True, text=True,
                                        check=False, env=environment, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                exported = json.loads(result.stdout.splitlines()[-1])
                self.assertEqual(exported["DORI_DISCORD_ALLOWED"],
                                 "1218071208197623880,1199770187738644652,1220331873079922810,1566842840716152962")
                self.assertEqual(exported["DORI_DISCORD_TRUSTED_CHANNELS"], "1218071208197623880,1566842840716152962")
                self.assertEqual(exported["DORI_DISCORD_NORMAL_CHANNELS"],
                                 "1199770187738644652,1220331873079922810")
                self.assertEqual(exported["DORI_DISCORD_TOKEN"], "private-token")
                if Path(command[0]).name in ("inbound", "ack"):
                    self.assertEqual(exported["DORI_DISCORD_TRUSTED_IDS"], "11111,22222")
                    self.assertEqual(exported["DORI_DISCORD_REPORT_CHANNELS"], "33333")
                    self.assertEqual(exported["DORI_DISCORD_BUG_REPORT_SOURCE"],
                                     "1212767017917218876:1566842840716152962")
                if Path(command[0]).name in ("context", "ack"):
                    self.assertEqual(exported["DORI_DISCORD_CONTEXT_EXCLUDED"], "1222942524839165982")
        records = json.loads((base / "state/helio-lead-sessions.json").read_text())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["project"], str(project))
        self.assertFalse((self.home / "helio-agent").exists())

    def test_project_path_from_helio_env_expands_home(self) -> None:
        settings = self.home / ".config/helio/helio.env"
        settings.parent.mkdir(parents=True)
        settings.write_text("HELIO_PROJECT=~/PythonProjects/elo-bot\n")
        settings.chmod(0o600)
        installer = runpy.run_path(str(INSTALLER))["install"]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            installer(self.home, False)
        project = self.home / "PythonProjects/elo-bot"
        files = runpy.run_path(str(INSTALLER))["plan"](self.home, project, "owner")
        self.assertIn(project / ".omo/omo.jsonc", [path for path, _, _ in files])
        self.assertFalse(Path("~").exists())
        configured = runpy.run_path(str(ROOT / "scripts/helio_payload.py"))["configured_project"]
        self.assertEqual(configured(self.home, {"HELIO_PROJECT": "~/PythonProjects/elo-bot"}), str(project))

    def test_symlinked_destination_is_refused(self) -> None:
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (self.home / ".dori").symlink_to(outside, target_is_directory=True)
        result = self.run_installer("--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_runtime_state_is_untouched(self) -> None:
        state = self.home / ".dori/elobot/state"
        state.mkdir(parents=True)
        marker = state / "existing"
        marker.write_text("preserve")
        result = self.run_installer("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text(), "preserve")
        self.assertEqual(list(state.iterdir()), [marker])

    def test_existing_dori_skill_does_not_block_install_or_change(self) -> None:
        skill = self.home / ".dori/src/skills/dori-mode"
        module = skill / "scripts/src/messenger/discord.ts"
        module.parent.mkdir(parents=True)
        module.write_text("independently installed module")
        (skill / "SKILL.md").write_text("independently installed skill")
        registration = self.home / ".agents/skills/dori-mode"
        registration.parent.mkdir(parents=True)
        registration.symlink_to(skill, target_is_directory=True)
        before = {path.relative_to(skill): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
                  for path in skill.rglob("*") if path.is_file()}

        result = self.run_installer("--apply")

        self.assertEqual(result.returncode, 0, result.stderr)
        after = {path.relative_to(skill): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
                 for path in skill.rglob("*") if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(registration.resolve(), skill)
        self.assertTrue((self.home / ".dori/elobot/reply.ts").is_file())

    def test_write_failure_reports_partial_install_and_preserves_state(self) -> None:
        state = self.home / ".dori/elobot/state"
        state.mkdir(parents=True)
        marker = state / "existing"
        marker.write_text("preserve")
        failing = self.home / ".dori/elobot/work-policy.md"
        original_open = Path.open

        def failing_open(path, *args, **kwargs):
            if path == failing and args and args[0] == "xb":
                raise PermissionError("simulated write failure")
            return original_open(path, *args, **kwargs)

        installer = runpy.run_path(str(INSTALLER))["install"]
        errors = io.StringIO()
        with patch.object(Path, "open", failing_open), redirect_stdout(io.StringIO()), redirect_stderr(errors):
            result = installer(self.home, True)

        self.assertEqual(result, 1)
        self.assertIn(str(failing), errors.getvalue())
        self.assertIn("partial", errors.getvalue().lower())
        self.assertTrue((self.home / ".dori/elobot/setup-prompt.md").is_file())
        self.assertEqual(marker.read_text(), "preserve")



if __name__ == "__main__":
    unittest.main()
