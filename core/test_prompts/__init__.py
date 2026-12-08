"""Stand-ins for the gitignored jarvis/*.md prompts, so the Faro tests run on a clean checkout."""

import unittest
from pathlib import Path
from unittest.mock import patch

TEST_PROMPT_DIR = Path(__file__).parent


def use_test_prompts():
    """Call from a test module's setUpModule(): read prompts from this folder until the module ends."""
    patcher = patch("jarvis.prompts.PROMPT_DIR", TEST_PROMPT_DIR)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
