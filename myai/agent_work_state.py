# Copyright 2026 n8n GmbH
#
# Adapted from Nod v0.8.2 (Apache-2.0), commit
# 0a16aa4d43aa637744fe4061f36dd89e3d529daa.
# MyAI modification: Python port of the pure task-status and task-headline
# functions only. This file does not include Nod's persistence or execution.
# See ../licenses/nod/LICENSE, NOTICE and SOURCES.json for source and terms.

"""Small pure-function port of Nod's task status presentation logic."""


def status(row):
    """Derive the public status from a stored-task row and active turn state."""
    if row["state"] != "open":
        return row["state"]
    if row["turn_status"] == "queued":
        return "queued"
    if row["turn_status"] == "running":
        return "working"
    if row["turn_status"] in ("failed", "paused", "held", "partial"):
        return row["turn_status"]
    if row["turn_status"] == "waiting" and not row["answered"]:
        return "needs_you"
    if row["waiting_for"]:
        return "waiting"
    if row["next_check"]:
        return "scheduled"
    return "needs_you"


def taskHeadline(task):
    """Return the same short headline chosen by Nod for a task status."""
    if task["status"] == "done" or task["status"] == "cancelled":
        return task["result"] or task["now"]
    if task["status"] == "needs_you":
        return task["question"] if task["question"] is not None else "Reply to continue this task."
    if task["status"] == "failed":
        return "This task failed. Reply to continue, or stop the task."
    return task["now"]
