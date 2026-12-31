"""Build independent data directories. This does not run a model or edit the submitted adapter."""

import shutil
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import data as d
from wording import clarify, NOTE


def verify(q, info):
    from harbor.models.task.task import Task

    task = d.WORK / "harbor" / q
    orig = d.WORK / "original" / q
    d.require(d.fingerprint(task) == info["task"], f"{q}: working task changed")
    d.require(
        d.fingerprint(orig)
        == info["environment"]
        == d.fingerprint(task / "environment"),
        f"{q}: Docker inputs differ",
    )
    d.require(
        d.prompt(q, "original") == d.prompt(q, "harbor") == Task(task).instruction,
        f"{q}: unequal effective prompt",
    )
    d.require(
        d.sha(d.prompt(q, "original").encode()) == info["prompt"],
        f"{q}: prompt changed",
    )
    cfg = tomllib.loads((task / "task.toml").read_text())
    d.require(
        cfg["agent"] == dict(network_mode="no-network", timeout_sec=900.0)
        and cfg["environment"]["network_mode"] == "public"
        and cfg["verifier"]["network_mode"] == "no-network"
        and cfg["verifier"]["environment_mode"] == "separate"
        and cfg["artifacts"] == ["/workspace/answer.json"],
        "Unexpected task policy",
    )


def question_files(question):
    """Host-side inputs for both the adapter and the original evaluator."""
    q = question.task_id
    row = d.M["questions"][q]
    files = {row["prompt"], row["solution"], *row["csv"]}
    files.update(question.files())
    if question.axes:
        # The adapter uses k and E. Upstream score_various_main also reads sp.
        files.add(f"client/Spectra/{question.category}_{question.variant}_sp.txt")
    missing = files.difference(d.M["files"])
    d.require(not missing, f"{q}: unpinned inputs: {sorted(missing)}")
    return files


def obtain_sources(selected):
    common = {n for n in d.M["files"] if n.startswith("adapter/") or n.endswith(".py")}
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(d.obtain, sorted(common)))
        adapter = str(d.SRC / "adapter")
        if adapter not in sys.path:
            sys.path.insert(0, adapter)
        from cme_spectrumbench.catalog import Question

        needed = set()
        for q in selected:
            needed.update(question_files(Question(int(q[1:]))))
        list(pool.map(d.obtain, sorted(needed - common)))
    return common | needed


def prepare(q):
    d.require(q in d.SMOKE, "Unexpected task")
    return prepare_selected([q])


def prepare_selected(questions):
    d.require(d.SUBSET == [f"q{i:03d}" for i in range(1, 191)], "Full source required")
    d.require(questions and set(questions) <= set(d.SUBSET), "Unexpected selection")
    # score_file loads the shared scorer from q001. Keep the manifest immutable.
    selected = sorted({"q001", *questions})
    inputs = obtain_sources(selected)
    from cme_spectrumbench.adapter import CMESpectrumBenchAdapter

    if d.WORK.exists():
        d.require(
            (d.WORK / ".generated").is_file() and not d.WORK.is_symlink(),
            "Use an empty prepared directory",
        )
        shutil.rmtree(d.WORK)
    d.WORK.mkdir(mode=0o700)
    (d.WORK / ".generated").touch()
    dest = d.WORK / "harbor"
    CMESpectrumBenchAdapter(dest, task_ids=selected, source_dir=d.SRC, split="full").run()
    info = {}
    for q in selected:
        task = dest / q
        raw = d.fingerprint(task)
        d.require(raw == d.M["generated"][q], f"Unexpected base for {q}")
        inst = task / "instruction.md"
        before = inst.read_text()
        after = clarify(before)
        d.require(
            after.count(NOTE) == 1
            and after.replace(NOTE, "") == before
            and "Print **ONLY**" in before,
            "Unapproved instruction change",
        )
        inst.write_text(after)
        orig = d.WORK / "original" / q
        (orig / "data").mkdir(parents=True)
        # The upstream side is built directly from the pinned CSV list and task prompt.
        # Same Linux base and Python libraries on both sides. No model-facing helper.
        dockerfile = (
            d.SRC / "adapter/cme_spectrumbench/task-template/environment/Dockerfile"
        )
        shutil.copyfile(dockerfile, orig / "Dockerfile")
        for item in d.M["questions"][q]["csv"]:
            shutil.copyfile(d.SRC / item, orig / "data" / Path(item).name)
        d.require(
            set(p.name for p in orig.iterdir()) == {"data", "Dockerfile"},
            "Unsuitable context",
        )
        d.require(
            all(p.suffix == ".csv" and p.is_file() for p in (orig / "data").iterdir()),
            "Only CSVs permitted",
        )
        for image in (task/"environment",orig):
            shutil.copyfile(d.BASE/"flash.json",image/"flash.json")
        for docker in [task/"environment"/"Dockerfile", orig/"Dockerfile"]:
            old=docker.read_text()
            install=("COPY flash.json /opt/flash.json\n"
                     "RUN apt-get update && apt-get install -y --no-install-recommends "
                     "nodejs npm ca-certificates git ripgrep bash && rm -rf /var/lib/apt/lists/*\n"
                     "RUN npm install -g node@22.22.0 @openai/codex@0.177.4 && mkdir /tmp/cme-version && CODEX_HOME=/tmp/cme-version codex --version | grep -Fx 'codex-cli 0.177.4' && rm -rf /tmp/cme-version\n")
            d.require(old.count("COPY data/")==1, "Unknown Docker instructions")
            docker.write_text(old.replace("COPY data/",install+"COPY data/"))
        file=task/"solution"/"answer.json"
        value=d.parse(file.read_bytes(),q)
        d.require(value is not None and d.score_file(q,file)==1 and d.evaluate(q,value)["signed"]==1,"Scorer check failed")
        info[q] = {
            "base": raw,
            "task": d.fingerprint(task),
            "environment": d.fingerprint(orig),
            "prompt": d.sha(d.prompt(q, "original").encode()),
            "csv": len(d.M["questions"][q]["csv"]),
        }
        verify(q, info[q])
    d.save(d.WORK / "manifest.json", info)
    print(
        f"Verified {len(inputs)} pinned files, {len(info)} base fingerprints, {len(info)} equivalent prompt and image pairs. No live calls."
    )
    return info


if __name__ == "__main__":
    prepare(sys.argv[1])
