"""Ask the model for a reminder and handle it in your own code when it is due.

With timer_prompts_to_client, the daemon hands a due timer's prompt to you
instead of running it as a turn. Needs an Obey that advertises session timers.
"""

from __future__ import annotations

from obey import Client

CAMP = "my-camp"
PROVIDER = "your-provider"
MODEL = "your-model"


def main() -> None:
    with Client.from_path(camp=CAMP) as client:
        session = client.create_session(
            provider=PROVIDER,
            model=MODEL,
            timer_owner="my-app:main",
            timer_prompts_to_client=True,
        )
        with session.attach(no_backfill=True) as stream:
            session.send("In ten minutes, ask me how the deploy went").wait()
            for timer in session.timers():
                print("pending:", timer.timer_id, timer.label, timer.due_at)
            for event in stream:
                if event.timer_fired is not None:
                    print("due:", event.timer_fired.label, event.timer_fired.prompt)
                    break
        session.stop()


if __name__ == "__main__":
    main()
