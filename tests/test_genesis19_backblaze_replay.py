"""Replay gates only. These are not performance or natural failure evidence."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import genesis19_backblaze_replay as r
from scripts import genesis19_backblaze_trial as trial


class TestFreezeGate(TestCase):
    def test_digest_mismatch_opens_no_panel(self):
        with TemporaryDirectory() as d, patch.object(trial, "panel") as panel:
            p = Path(d)
            (p / "freeze.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "digest differs"):
                r.replay(p, p, "0" * 64, "final")
            panel.assert_not_called()

    def test_source_change_opens_no_panel(self):
        with TemporaryDirectory() as d, patch.object(trial, "panel") as panel:
            p = Path(d)
            f = p / "freeze.json"
            f.write_text(json.dumps({"sources_sha256": {}}))
            with self.assertRaisesRegex(ValueError, "source changed"):
                r.replay(p, p, r.fit.sha(f), "final")
            panel.assert_not_called()
