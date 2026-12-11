"""Run a job through a durable session and pick it up again after a restart.

The job file holds the prompt, an idempotency key and, once created, the
session. Run this script, stop it at any point, and run it again: the daemon
returns the original turn instead of running the prompt twice.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

from obey import Client, SessionRef

CAMP = "my-camp"
PROVIDER = "your-provider"
MODEL = "your-model"


def main(path: str = "job.json") -> None:
    store = Path(path)
    if store.exists():
        job = json.loads(store.read_text())
    else:
        job = {"prompt": "Draft release notes for the last ten commits", "key": uuid.uuid4().hex}
        store.write_text(json.dumps(job))  # save the key before sending

    with Client.from_path(camp=CAMP) as client:
        if "session" in job:
            session = client.open_session(SessionRef(*job["session"]))
        else:
            session = client.create_session(provider=PROVIDER, model=MODEL)
            job["session"] = [session.ref.camp_id, session.ref.session_id]
            store.write_text(json.dumps(job))

        turn = session.send(job["prompt"], idempotency_key=job["key"])
        print(turn.wait().text)


if __name__ == "__main__":
    main(*sys.argv[1:])
