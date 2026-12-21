"""The browser's Markdown renderer never lets note text become markup. Runs tests/markdown_fuzz.mjs with Node."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node 18+")
def test_note_text_never_becomes_markup():
    script = Path(__file__).with_name("markdown_fuzz.mjs")
    result = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stdout + result.stderr
