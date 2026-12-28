---
name: needs-owner
description: Escalate a blocker that requires the owner to provide credentials, grant approval, or make a decision that changes the goal.
---

# Ask the owner to unblock the work

Use this only when you are blocked on something the owner alone can resolve. Finish any work that can proceed independently first.

Run `needs-owner "Describe the blocker and the exact action you need the owner to take."` on the dashboard host. Include the relevant repo or link in the message and leave out secrets.

The escalation appears in Today and goes to Poke when Poke forwarding and agent escalation notifications are enabled. Send one message per blocker. Use the normal conversation or dashboard for status updates.
