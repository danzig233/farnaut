"""Local measurement helpers. No screenshot contents, arguments or credentials are logged."""
from collections import defaultdict
import json
from pathlib import Path
import statistics
import sys
import time


def measure(controller, run, task, mode, args):
    before = controller.response_bytes
    start = time.perf_counter()
    value = run(*args)
    elapsed = time.perf_counter() - start
    return {"task": task, "mode": mode, "ms": round(elapsed * 1000, 2),
            "bytes": controller.response_bytes - before, "images": len(value.get("images", []))}


def aggregate(lines):
    """One JSON line per attempt. Sum retries and extra images before comparing trials."""
    trials = defaultdict(list)
    for line in lines:
        row = json.loads(line)
        key = tuple(row[k] for k in ("model", "task", "mode", "trial"))
        for k in ("inputTokens", "bytes", "ms", "misclicks"):
            if not isinstance(row[k], (int, float)) or row[k] < 0:
                raise ValueError(f"Missing or invalid measured value for {k}")
        if not isinstance(row["success"], bool):
            raise ValueError("success must be boolean")
        trials[key].append(row)
    groups = defaultdict(list)
    for (model, task, mode, trial), attempts in trials.items():
        sums = {k: sum(row[k] for row in attempts) for k in ("inputTokens", "bytes", "ms", "misclicks")}
        groups[(model, task, mode)].append({**sums, "success": attempts[-1]["success"], "attempts": len(attempts)})
    for (model, task, mode), items in groups.items():
        averages = {k: round(statistics.mean(i[k] for i in items), 3) for k in items[0]}
        yield {"model": model, "task": task, "mode": mode, "trials": len(items), "mean": averages}


if __name__ == "__main__":
    with Path(sys.argv[1]).open(encoding="utf-8") as data:
        for result in aggregate(data):
            print(json.dumps(result, ensure_ascii=False))
