"""Generate one independent Harbor task per published question."""

import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

from .catalog import PARITY, Question, numbers

REVISION = "93bfc26f6e84f16869fbab9a85aa8a75604cf994"
BASE_URL = (
    f"https://huggingface.co/datasets/jingene/CMESpectrumBench/resolve/{REVISION}"
)
TEMPLATE = Path(__file__).parent / "task-template"


def download(cache: Path, name: str) -> None:
    target = cache / name
    if target.is_file() and target.stat().st_size:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        try:
            with urlopen(f"{BASE_URL}/{name}", timeout=60) as response:
                data = response.read()
                if not data or response.headers.get_content_type() == "text/html":
                    raise ValueError(f"Invalid dataset response for {name}")
            with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
                tmp.write(data)
            Path(tmp.name).replace(target)
            return
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def render(question: Question, source: Path, dest: Path) -> None:
    values = numbers(source / question.solution)
    sigma, scale = question.parameters(source, values[0])
    vector = len(values) > 1
    reference = {"values": values, "sigma": sigma, "scale": scale}
    answer = [v * scale for v in values]
    prompt = (source / question.prompt).read_text(encoding="utf-8").strip()
    prompt = prompt.replace("{num}", str(len(values)))
    shutil.copytree(TEMPLATE, dest)
    data = dest / "environment/data"
    data.mkdir()
    for name in question.csv_files:
        shutil.copyfile(source / name, data / Path(name).name)
    spec = dest / "task.toml"
    spec.write_text(
        spec.read_text().format(
            task_id=question.task_id,
            group=question.group,
            number=question.number,
            revision=REVISION,
        )
    )
    instruction = dest / "instruction.md"
    shape = (
        f"a flat JSON array of {len(values)} numbers" if vector else "one JSON number"
    )
    instruction.write_text(
        instruction.read_text(encoding="utf-8").format(
            prompt=prompt,
            shape=shape,
            files=", ".join(f"`{Path(name).name}`" for name in question.csv_files),
        ),
        encoding="utf-8",
    )
    (dest / "solution/answer.json").write_text(
        json.dumps(answer if vector else answer[0], allow_nan=False) + "\n"
    )
    (dest / "tests/reference.json").write_text(
        json.dumps(reference, allow_nan=False) + "\n"
    )


class CMESpectrumBenchAdapter:
    def __init__(
        self,
        output_dir: Path,
        limit: int | None = None,
        overwrite: bool = False,
        task_ids: list[str] | None = None,
        split: str = "full",
        source_dir: Path | None = None,
    ):
        self.output_dir = Path(output_dir)
        self.limit = limit
        self.overwrite = overwrite
        self.task_ids = task_ids
        self.split = split
        self.source_dir = source_dir

    def select(self) -> list[Question]:
        if self.split not in ("full", "parity"):
            raise ValueError(f"Unknown split: {self.split}")
        if self.limit is not None and self.limit < 1:
            raise ValueError("--limit must be positive")
        ids = PARITY if self.split == "parity" else range(1, 191)
        tasks = [Question(i) for i in ids]
        if self.task_ids is not None:
            wanted = set(self.task_ids)
            unknown = wanted.difference(q.task_id for q in tasks)
            if unknown:
                raise ValueError(f"Unknown task IDs in {self.split}: {sorted(unknown)}")
            tasks = [q for q in tasks if q.task_id in wanted]
        return tasks[: self.limit]

    def run(self) -> None:
        selected = self.select()
        tasks = [
            q
            for q in selected
            if self.overwrite or not (self.output_dir / q.task_id).exists()
        ]
        files = sorted({f for q in tasks for f in q.files()})
        source = self.source_dir
        if source is None:
            source = Path.home() / ".cache" / "cme-spectrumbench" / REVISION
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(partial(download, source), files))
        # Check the whole selection before publishing or overwriting any tasks.
        for name in files:
            path = source / name
            if not path.is_file() or not path.stat().st_size:
                raise FileNotFoundError(f"Missing or empty source file: {path}")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        for q in tasks:
            dest = self.output_dir / q.task_id
            with TemporaryDirectory(dir=self.output_dir) as tmp:
                staged = Path(tmp) / q.task_id
                render(q, source, staged)
                if dest.exists():
                    if (
                        not self.overwrite
                        or dest.is_symlink()
                        or not (dest / "task.toml").is_file()
                    ):
                        raise FileExistsError(f"Refusing to replace {dest}")
                    shutil.rmtree(dest)
                staged.rename(dest)
        print(
            f"Generated {len(tasks)} tasks in {self.output_dir} ({len(selected) - len(tasks)} skipped)"
        )
