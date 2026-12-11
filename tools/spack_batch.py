"""
Run the Spack dependency analysis on its own, for the collect workflow.

Spack loads package repositories' recipes, which are Python, so this runs
in a workflow job that holds no credentials. It reads the request that
`orchestrator.py --spack-request` wrote, clones the package repositories
it names and runs tools/spack_dependencies.py under `spack python` (see
SpackDependencyCollector.collect), and writes {"spack": result} to OUTPUT,
with null when Spack isn't on PATH or the analysis failed.
`orchestrator.py --spack-data OUTPUT` then uses that result.

    python tools/spack_batch.py spack-request.json spack-data.json
"""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collectors.dependencies import SpackDependencyCollector  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser("spack_batch", description=__doc__.split("\n\n")[1].strip())
    parser.add_argument("request", type=Path, help="orchestrator.py --spack-request's output")
    parser.add_argument("output", type=Path, help="JSON file to write")
    parser.add_argument("--timeout", type=float, default=1800, help="seconds for the `spack python` run")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    request = json.loads(args.request.read_text())
    collector = SpackDependencyCollector({"spack": {"timeout": args.timeout}})
    result = asyncio.run(collector.collect(request.get("packages") or [], request.get("spack_repos") or []))
    args.output.write_text(json.dumps({"spack": result}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
