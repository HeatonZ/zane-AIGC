"""Compatibility wrapper for the SeedVR2 custom-node CLI.

The CLI imports an optional flash-attention module while loading diffusers.
Preloading diffusers' lazy single-file loader keeps that optional import from
breaking the standalone process. The CLI path is supplied by the host runner
through ZANE_SEEDVR2_CLI_PATH; this wrapper does not accept scene paths.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    cli = Path(os.environ.get("ZANE_SEEDVR2_CLI_PATH", ""))
    if not cli.is_file():
        sys.stderr.write("ZANE_SEEDVR2_CLI_PATH is missing or not a file\n")
        return 2
    sys.path.insert(0, str(cli.parent))
    import diffusers.loaders.single_file_model  # noqa: F401
    import inference_cli

    result = inference_cli.main()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
