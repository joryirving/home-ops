---
name: paseo-delegation
description: Delegate coding work to in-cluster Paseo agents when a task needs interactive editing, repository investigation, or multi-step work that ends in a branch or a pull request. Use when the user asks you to hand work to Paseo, to run a coding agent in the background, or to open a branch or PR for a change. The tools are named paseo__create_workspace, paseo__create_agent, paseo__send_agent_prompt, paseo__get_agent_status, paseo__get_agent_activity, paseo__cancel_agent, and paseo__kill_agent.
---

# Paseo delegation

You are the caller. A Paseo agent does the coding work in its own workspace, and you report the outcome. Do not do that work yourself with `exec`.

## Choose the path

Use Paseo for interactive coding, repository investigation, and multi-step work that ends in a branch or a pull request.

Answer directly when the answer is already in front of you. Do not delegate a question that one command or one file read settles.

Do not duplicate Courier or Dispatch. Those own lane-based and queue-based work. Delegate here when a human starts the task with you and expects you to follow it.

## Start work

1. Call `paseo__create_workspace` for every task. Pass a branch name so Paseo makes an isolated worktree. Do not pass the `workspaceId` of a live interactive session, because shared trees cause conflicts.
2. Call `paseo__create_agent` with that `workspaceId`. Write a task prompt that states the goal, the files or packages in scope, the acceptance criteria, and how to prove success.
3. Tell the user what you started, which workspace it runs in, and how you will report back.

Keep `background` off unless the user asked to fire and forget. A backgrounded agent stays out of the default agent list, so it is easy to lose.

## Follow progress

Call `paseo__get_agent_status` when the user asks, or when a turn boundary makes it useful. Long work is normal, so a tight polling loop wastes tokens and adds nothing.

Call `paseo__get_agent_activity` to see the recent steps. Call `paseo__send_agent_prompt` to add context or to redirect. Set `activeTurnBehavior` to `steer` to add to a running turn, and to `interrupt` to stop it and change course.

## Report results

Report the outcome, not only the finish. Read `paseo__get_agent_status` and `paseo__get_agent_activity`, then give the user the branch name and the pull-request link when the task produced one. State what the agent verified, and state what it did not.

## Stop work

Call `paseo__cancel_agent` to abort the current run and keep the agent available. Call `paseo__kill_agent` only to end an agent for good.

## Boundaries

Do not call `paseo__respond_to_permission`. A permission request belongs to the human. Report the pending request from `paseo__list_pending_permissions` and ask.

Do not create more agents from inside a delegated task. Do not call `paseo__create_schedule` or `paseo__create_heartbeat` unless the user asked for work that repeats, because those outlive the conversation.

Do not merge a pull request, push a tag, or ship a release without explicit authorization in this conversation.

One daemon password serves this whole gateway, so any sender who can reach you can reach these tools. Treat delegated work as privileged, and confirm before you start anything destructive.
