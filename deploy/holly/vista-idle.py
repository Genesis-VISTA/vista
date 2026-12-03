#!/usr/bin/env python3
"""
Is VISTA idle enough to restart? The upgrade runbook's drain check
(deploy/holly/README.md, "Upgrade"). Read-only: it opens the database with
mode=ro and changes nothing.

    sudo python3 deploy/holly/vista-idle.py [path/to/vista.db]

Prints what a restart would cut short, and exits 0 when that is nothing:

  * turns running now: cut off, and shown to the researcher as interrupted;
  * background commands in a sandbox: they do not survive a restart, and are
    recorded as interrupted (docs/background-tasks.md, "Quitting and deleting").

Job watches are counted but do not block: they resume at startup and read their
job at once, so a job that ended during the restart is still reported.

Only the standard library, so it runs with Holly's own python3, outside the
container.
"""

import sqlite3
import sys

DB = sys.argv[1] if len(sys.argv) > 1 else "/scratch/vista/data/vista.db"


def main() -> int:
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    turns = db.execute(
        "select count(*) from chat_session where run_state = 'running'"
    ).fetchone()[0]
    commands = db.execute(
        "select count(*) from background_task"
        " where kind = 'command' and state in ('running', 'paused')"
    ).fetchone()[0]
    watches = db.execute(
        "select count(*) from background_task"
        " where kind = 'job_watch' and state in ('running', 'watching', 'paused')"
    ).fetchone()[0]
    print(f"turns running:        {turns}")
    print(f"background commands:  {commands}")
    print(f"job watches:          {watches} (resume after the restart)")
    if turns or commands:
        print("BUSY: a restart now cuts these short; wait, or announce and go ahead")
        return 1
    print("IDLE: safe to restart")
    return 0


if __name__ == "__main__":
    sys.exit(main())
