# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Wait for GAIA's machine-wide eval lock, hold it, and run a command under it.

Children get GAIA_EVAL_NO_LOCK=1 because this process already holds the lock,
so no other session's eval can slip in between two of our categories. While the
file $FT_WORK/PAUSE exists, it waits before taking the lock.

usage: python hold_lock.py LABEL -- CMD [ARGS ...]
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def main():
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        raise SystemExit(__doc__)
    from gaia.daemon.lock import try_lock, unlock
    from gaia.eval.eval_lock import HOLDER_FILE, LOCK_FILE

    label, cmd = sys.argv[1], sys.argv[3:]
    work = os.environ.get("FT_WORK") or str(Path.home() / ".cache" / "gaia-finetune")
    pause = Path(work) / "PAUSE"
    while pause.exists():
        time.sleep(5)
    fd = os.open(str(LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o644)
    waited = 0
    while not try_lock(fd):
        if waited % 300 < 1:
            print(f"waiting for eval lock ({waited}s)", flush=True)
        time.sleep(1)
        waited += 1
    HOLDER_FILE.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "command": f"fine-tune: {label}",
                "started": time.time(),
            }
        ),
        encoding="utf-8",
    )
    try:
        rc = subprocess.call(cmd, env={**os.environ, "GAIA_EVAL_NO_LOCK": "1"})
    finally:
        HOLDER_FILE.unlink(missing_ok=True)
        unlock(fd)
        os.close(fd)
    sys.exit(rc)


if __name__ == "__main__":
    main()
