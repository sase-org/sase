"""Handler for ``sase agent`` subcommands."""

from __future__ import annotations

import argparse
import sys


def handle_agent_command(args: argparse.Namespace) -> None:
    """Dispatch to the appropriate agent sub-handler."""
    sub = getattr(args, "agent_subcommand", None) or "list"

    if sub == "list":
        from sase.agents.cli_list import handle_agents_list

        handle_agents_list(args)
        sys.exit(0)

    if sub == "load":
        from sase.agents.cli_load import handle_agents_load

        handle_agents_load(args)
        sys.exit(0)

    if sub == "escalation":
        from sase.agents.cli_escalation import handle_agent_escalation

        sys.exit(handle_agent_escalation(args))

    if sub == "kill":
        from sase.agents.cli_kill import handle_agents_kill

        handle_agents_kill(args)
        # handle_agents_kill calls sys.exit() itself with the appropriate code
        return

    if sub == "show":
        from sase.agents.cli_show import handle_agents_show

        handle_agents_show(args)
        sys.exit(0)

    if sub == "sync":
        from sase.agents.cli_sync import handle_agents_sync

        sys.exit(handle_agents_sync(args))

    if sub == "tribe":
        from sase.agents.cli_tribe import handle_agents_tribe

        handle_agents_tribe(args)
        sys.exit(0)

    if sub == "tab":
        from sase.agents.cli_tab import handle_agents_tab

        handle_agents_tab(args)
        sys.exit(0)

    if sub == "archive":
        from sase.agents.cli_archive import handle_agents_archive

        handle_agents_archive(args)
        return

    if sub == "auto-restart":
        from sase.agents.cli_auto_restart import handle_agents_auto_restart

        sys.exit(handle_agents_auto_restart(args))

    if sub == "artifacts":
        if getattr(args, "artifacts_subcommand", None) == "layout":
            from sase.agents.cli_artifacts_layout import handle_agents_artifacts_layout

            handle_agents_artifacts_layout(args)
            sys.exit(0)

        print("Usage: sase agent artifacts {layout}")
        sys.exit(1)

    if sub == "drain":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "escalate":
        from sase.agents.cli_escalate import handle_agents_escalate

        sys.exit(handle_agents_escalate(args))

    if sub == "hijack":
        from sase.agents.cli_hijack import handle_agents_hijack

        sys.exit(handle_agents_hijack(args))

    if sub == "hold":
        from sase.agents.cli_hold import handle_agents_hold

        sys.exit(handle_agents_hold(args))

    if sub == "index":
        from sase.agents.cli_index import handle_agents_index

        handle_agents_index(args)
        sys.exit(0)

    if sub == "names":
        from sase.agents.cli_names import handle_agents_names

        handle_agents_names(args)
        sys.exit(0)

    if sub == "persist-cleanup":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "persist-directive":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "persist-hijack":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "persist-recover":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "prompts":
        from sase.agents.cli_prompts import handle_agents_prompts

        sys.exit(handle_agents_prompts(args))

    if sub == "restart":
        from sase.agents.cli_restart import handle_agents_restart

        sys.exit(handle_agents_restart(args))

    if sub == "readopt":
        from sase.agents.cli_readopt import handle_agent_readopt

        sys.exit(handle_agent_readopt(args))

    if sub == "recover":
        from sase.agents.cli_recover import handle_agents_recover

        sys.exit(handle_agents_recover(args))

    if sub == "search":
        from sase.agents.cli_search import handle_agents_search

        sys.exit(handle_agents_search(args))

    if sub == "revert":
        from sase.ops.commands.agent import handle_agent_operation

        sys.exit(handle_agent_operation(args))

    if sub == "url":
        from sase.agents.cli_url import handle_agent_url

        sys.exit(handle_agent_url(args))

    if sub == "wait":
        from sase.agents.cli_wait import handle_agents_wait

        sys.exit(handle_agents_wait(args))

    print(
        "Usage: sase agent "
        "{archive,artifacts,auto-restart,drain,escalate,escalation,hijack,hold,index,kill,list,load,names,"
        "persist-cleanup,persist-directive,persist-hijack,persist-recover,prompts,"
        "readopt,recover,restart,revert,search,show,sync,tab,tribe,url,wait}"
    )
    sys.exit(1)
