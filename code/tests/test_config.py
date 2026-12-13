import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from config import DEFAULT_MODEL, ConfigError, Settings


class ConfigTests(unittest.TestCase):
    def test_environment_precedes_local_settings(self):
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text("GEMINI_API_KEY=file-placeholder\nGEMINI_MODEL=gemini-file\n", encoding="utf-8")
            with patch.dict(os.environ, {"GEMINI_API_KEY": "env-placeholder", "GEMINI_MODEL": "gemini-override"}, clear=True):
                settings = Settings.from_environment(env_file)
        self.assertEqual(settings.model, "gemini-override")
        self.assertEqual(settings.api_key, "env-placeholder")
        self.assertNotIn("env-placeholder", repr(settings))

    def test_offline_is_default_without_local_configuration(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            settings = Settings.from_environment(Path(temporary) / ".env")
        self.assertEqual(settings.mode, "offline")
        self.assertEqual(settings.model, DEFAULT_MODEL)
        self.assertIsNone(settings.api_key)

    def test_invalid_value_is_not_disclosed(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"CAMPAIGNIQ_MAX_API_CALLS": "redacted"}, clear=True):
            with self.assertRaisesRegex(ConfigError, "CAMPAIGNIQ_MAX_API_CALLS") as error:
                Settings.from_environment(Path(temporary) / ".env")
        self.assertNotIn("redacted", str(error.exception))
