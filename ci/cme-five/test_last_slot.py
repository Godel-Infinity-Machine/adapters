import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import last_slot as final
import round_one as r
from test_round_one import rows


class LastSlot(unittest.TestCase):
    def test_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            event.write_text(json.dumps(dict(before=final.PARENT, after="new",
                                             head_commit=dict(message=final.MESSAGE))))
            env = dict(GITHUB_REPOSITORY="Godel-Infinity-Machine/adapters",
                       GITHUB_REF="refs/heads/" + final.BRANCH, GITHUB_EVENT_NAME="push",
                       GITHUB_RUN_ATTEMPT="1", GITHUB_SHA="new", GITHUB_EVENT_PATH=str(event),
                       CME_QUESTION="q091", CME_SLOT=final.TARGET, CME_LIMIT="1800",
                       CME_RELEASE=final.PRIOR_HASH)
            with patch.dict(os.environ, env):
                for q in r.ALL:
                    for side in r.SIDES:
                        with patch.dict(os.environ, CME_QUESTION=q, CME_SLOT=f"{q}-{side}"):
                            if (q, side) == ("q091", "original"):
                                final.invocation(q, side)
                            else:
                                with self.assertRaises(ValueError):
                                    final.invocation(q, side)
                for key in env.keys() - {"GITHUB_EVENT_PATH"}:
                    with patch.dict(os.environ, {key: "2"}), self.assertRaises(ValueError):
                        final.invocation("q091", "original")
                event.write_text(json.dumps(dict(before="other")))
                with self.assertRaises(ValueError):
                    final.invocation("q091", "original")

    def test_merge_and_integrity(self):
        data = rows(sorted(r.ALL))
        for row in data:
            if row["slot"].startswith("q091-"):
                row["match"] = final.MATCH
        new, = [a for a in data if a["slot"] == final.TARGET]
        old = sorted((a for a in data if a != new), key=lambda a: a["slot"])
        with patch.object(final, "PRIOR_HASH", r.digest(old)), patch.dict(
                os.environ, GITHUB_RUN_ID="42", GITHUB_SHA="new"):
            item = dict(run="42", commit="new", rows=[new])
            self.assertEqual(len(final.merge(old, item)), 380)
            timeout = dict(new, submitted=False, timed_out=True)
            self.assertTrue(final.merge(old, dict(item, rows=[timeout]))[-1]["timed_out"])
            for bad in [old[:-1], old + [old[0]], [old[1]] + old[1:],
                        [dict(old[0], submitted=False)] + old[1:]]:
                with self.assertRaises(ValueError):
                    final.merge(bad, item)
            for bad in (dict(run="old"), dict(commit="wrong"), dict(rows=[]),
                        dict(rows=[new, new]), dict(rows=[dict(new, slot="q091-harbor")]),
                        dict(rows=[dict(new, match="wrong")]), dict(rows=[dict(new, ok=False)]),
                        dict(rows=[dict(new, reason="incomplete_chunked_read")])):
                with self.assertRaises(ValueError):
                    final.merge(old, dict(item, **bad))

    def test_interruption_is_not_scored(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(r, "ROOT", Path(tmp)):
            (r.ROOT / "sealed").mkdir()
            (r.ROOT / "sealed" / (final.TARGET + ".cms")).write_bytes(b"test")
            folder = r.ROOT / "private" / "original"
            folder.mkdir(parents=True)
            (folder / "interrupted.json").write_text("{}")
            with redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
                final.receipt()
            self.assertFalse((r.ROOT / "checks").exists())
