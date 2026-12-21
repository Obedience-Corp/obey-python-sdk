"""Run a prompt on a pool, find its free slots and read usage by machine.

Needs Obey 0.15.0 or later. Provider and model are both the pool's name.
"""

from __future__ import annotations

from obey import Client, UsageRollupRequest

CAMP = "my-camp"
POOL = "team-pool"


def main() -> None:
    with Client.from_path(camp=CAMP) as client:
        result = client.run_prompt(
            "Summarize the open work", provider=POOL, model=POOL, min_context=32768
        )
        print(result.text)

        for pool in client.pools(POOL).pools:
            free = sum(m.available_slots for m in pool.members if m.enabled)
            print(f"{pool.name}: {free} of {pool.total_slots} slots free")

        rollup = client.usage_rollup(UsageRollupRequest(since="24h", by=("machine",)))
        for row in rollup.rows:
            print(row.machine, row.attempts, row.tokens_input + row.tokens_output)
        for gap in rollup.unavailable:
            print("no usage from", gap.machine, gap.reason)


if __name__ == "__main__":
    main()
