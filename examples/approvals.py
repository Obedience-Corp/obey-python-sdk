"""Answer the pending tool calls of a supervised session.

Calls to the tools in ALLOWED are approved and every other call is denied.
Usage: python approvals.py CAMP_ID SESSION_ID
"""

from __future__ import annotations

import sys

from obey import ApprovalDecision, Client, SessionRef

ALLOWED = {"campaign_working_dir", "fetch_url"}


def main(camp_id: str, session_id: str) -> None:
    with Client.from_path() as client:
        session = client.open_session(SessionRef(camp_id, session_id))
        for approval in session.pending_approvals():
            allowed = approval.tool_name in ALLOWED
            reason = "" if allowed else f"{approval.tool_name} is not allowed here"
            session.respond_approval(
                ApprovalDecision(call_id=approval.call_id, approve=allowed, reason=reason)
            )
            print(approval.tool_name, "approved" if allowed else "denied")


if __name__ == "__main__":
    main(*sys.argv[1:3])
