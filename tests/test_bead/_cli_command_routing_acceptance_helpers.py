"""Shared public aliases for acceptance tests split across modules."""

from tests.test_bead import test_cli_command_routing as _routing

arrange_ambiguous_update = _routing._arrange_ambiguous_update
arrange_last_operand_missing = _routing._arrange_last_operand_missing
arrange_mixed_shorthand_full_update = _routing._arrange_mixed_shorthand_full_update
arrange_mixed_store_update = _routing._arrange_mixed_store_update
arrange_unavailable_update = _routing._arrange_unavailable_update
assert_dependencies = _routing._assert_dependencies
assert_missing = _routing._assert_missing
assert_notes_contain = _routing._assert_notes_contain
assert_plus_ones = _routing._assert_plus_ones
assert_status = _routing._assert_status
install_enabled_snapshots = _routing._install_enabled_snapshots
registered_bead_subcommands = _routing._registered_bead_subcommands
revision_chain = _routing._revision_chain
route_enabled_projects = _routing._route_enabled_projects
route_only_enabled_owner = _routing._route_only_enabled_owner
run_bead_entry = _routing._run_bead_entry
seed_closed_issue = _routing._seed_closed_issue
seed_deep_historical_issue = _routing._seed_deep_historical_issue
seed_dependency_pair = _routing._seed_dependency_pair
seed_issue = _routing._seed_issue
snapshot = _routing._snapshot
tree_state = _routing._tree_state
