from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_rulec import defaults

ROOT = Path(__file__).resolve().parent.parent


class BundledDefaultsTest(unittest.TestCase):
    def setUp(self) -> None:
        # Isolate the per-user state dir: the developer machine may have a
        # real <state>/config override that must not leak into assertions.
        import os

        self._state = tempfile.TemporaryDirectory()
        self._previous_env = os.environ.get("AI_RULEC_STATE")
        os.environ["AI_RULEC_STATE"] = self._state.name

    def tearDown(self) -> None:
        import os

        if self._previous_env is None:
            os.environ.pop("AI_RULEC_STATE", None)
        else:
            os.environ["AI_RULEC_STATE"] = self._previous_env
        self._state.cleanup()

    def test_bundled_files_exist_and_parse(self) -> None:
        import yaml

        for name in defaults.DEFAULTS:
            path = defaults.bundled(name)
            self.assertTrue(path.is_file(), path)
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, path)

    def test_bundled_matches_repo_copy(self) -> None:
        """Repo copies and shipped defaults must not drift apart."""
        for name, (filename, local) in defaults.DEFAULTS.items():
            repo_copy = ROOT / local
            if not repo_copy.is_file():
                continue
            self.assertEqual(
                repo_copy.read_text(encoding="utf-8"),
                defaults.bundled(name).read_text(encoding="utf-8"),
                f"{local} and ai_rulec/data/{filename} differ; copy one over the other",
            )

    def test_unknown_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            defaults.bundled("nope")

    def test_explicit_path_wins(self) -> None:
        self.assertEqual(defaults.resolve("agents", "/tmp/x.yaml"), "/tmp/x.yaml")

    def test_local_override_beats_bundled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp)
            (harness / "config").mkdir()
            override = harness / "config" / "agents.yaml"
            override.write_text("agents: {}\n", encoding="utf-8")
            previous = Path.cwd()
            try:
                import os

                os.chdir(harness)
                self.assertEqual(defaults.resolve("agents"), "config/agents.yaml")
                self.assertEqual(
                    defaults.resolve("services"), str(defaults.bundled("services"))
                )
            finally:
                os.chdir(previous)


    def test_state_dir_override_beats_bundled(self) -> None:
        import os
        from ai_rulec import paths

        config_dir = paths.state_dir() / "config"
        config_dir.mkdir(parents=True)
        (config_dir / "services.yaml").write_text("services: {}\n", encoding="utf-8")
        # a neutral CWD: the repo checkout has its own config/services.yaml,
        # which would (correctly) win as the project-local override
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                resolved = defaults.resolve("services")
            finally:
                os.chdir(previous)
        self.assertEqual(resolved, str(config_dir / "services.yaml"))

    def test_project_local_beats_state_dir(self) -> None:
        import os
        from ai_rulec import paths

        config_dir = paths.state_dir() / "config"
        config_dir.mkdir(parents=True)
        (config_dir / "agents.yaml").write_text("agents: {}\n", encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp)
            (harness / "config").mkdir()
            (harness / "config" / "agents.yaml").write_text("agents: {}\n", encoding="utf-8")
            previous = Path.cwd()
            try:
                os.chdir(harness)
                self.assertEqual(defaults.resolve("agents"), "config/agents.yaml")
            finally:
                os.chdir(previous)

    def test_bundled_fallback_in_neutral_cwd(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                self.assertEqual(
                    defaults.resolve("packs"), str(defaults.bundled("packs"))
                )
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
