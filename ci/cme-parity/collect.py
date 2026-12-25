"""Only encrypt trial receipts, never include the key, workspace, environment or console logs."""

import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile


def archive():
    root = Path("results")
    keep = []
    for item in sorted(root.rglob("*")):
        if not item.is_file() or item.is_symlink():
            continue
        rel = item.relative_to(root)
        if rel.parts[0] not in ("full", "smoke", "protocol.json", "binding.json"):
            continue
        if item.name not in {
            "config.json",
            "row.json",
            "usage.json",
            "answer.json",
            "trace.json",
            "summary.json",
            "trials.csv",
            "result.json",
            "protocol.json",
            "binding.json",
            "reward.txt",
            "fault.json",
        }:
            continue
        if "jobs" in rel.parts and item.name not in {"result.json", "reward.txt"}:
            continue
        keep.append(item)
    with tempfile.TemporaryDirectory() as temp:
        archive_path = Path(temp) / "receipts.tgz"
        with tarfile.open(archive_path, "w:gz") as target:
            for path in keep:
                blob = path.read_bytes()
                # Only allow JSON records and the two numerical output formats.
                if path.suffix == ".json":
                    json.loads(blob)
                if path.suffix == ".txt":
                    float(blob)
                meta = tarfile.TarInfo(str(path.relative_to(root)))
                meta.size = len(blob)
                meta.mode = 0o600
                target.addfile(meta, io.BytesIO(blob))
        subprocess.run(
            [
                "openssl",
                "cms",
                "-encrypt",
                "-aes-256-gcm",
                "-binary",
                "-outform",
                "DER",
                "-in",
                str(archive_path),
                "-out",
                "receipts.cms",
                "receipts.crt",
            ],
            check=True,
        )
    print("Encrypted receipt files:", len(keep))


if __name__ == "__main__":
    os.umask(0o077)
    archive()
