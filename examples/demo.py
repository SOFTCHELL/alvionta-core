import json
from pathlib import Path
from tempfile import TemporaryDirectory

from alvionta_core import Queue, TaskSpec


def main():
    with TemporaryDirectory() as directory:
        q = Queue(Path(directory) / "demo.sqlite")
        run = q.create_run([TaskSpec("draft", reserve=5),
                            TaskSpec("review", ("draft",), reserve=3),
                            TaskSpec("package", ("review",))], budget=8)
        while job := q.claim(run):
            assert q.finish(job, {"stage": job.key, "inputs": job.inputs})
        print(json.dumps(q.snapshot(run), indent=2))


if __name__ == "__main__":
    main()
