"""Print activity from every session in a camp as it happens. Stop with Ctrl-C."""

from __future__ import annotations

from obey import Client

CAMP = "my-camp"


def main() -> None:
    with Client.from_path(camp=CAMP) as client, client.observe(follow=True, tail=20) as stream:
        for event in stream:
            # Recent history arrives as pages; live activity as single events.
            if event.history is not None:
                for entry in event.history.entries:
                    print(entry.session.session_id, entry.activity_type, entry.message)
            else:
                print(event.session.session_id, event.kind)


if __name__ == "__main__":
    main()
