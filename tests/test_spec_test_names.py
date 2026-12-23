"""Every test name the P1 plan pins exists, or the departure that replaced it is stated.

The plan's Tests blocks (Tasks 1-11) name the tests that pin its behaviour. A test renamed or
rewritten to pin something else hides that the behaviour departed from the plan, so each such
test is listed here and named in the departures section of the module reference, which says
what the plan pinned and why the code does otherwise.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

_TESTS_DIR: Final = Path(__file__).resolve().parent
_MODULE_REFERENCE: Final = _TESTS_DIR.parent / "docs" / "systemdesign" / "module_reference.md"
_DEPARTURES_HEADING: Final = "## Departures from the P1 plan"

#: Test modules the plan names.
SPEC_TEST_MODULES: Final = (
    "test_domain_records",
    "test_domain_paths",
    "test_domain_exetype",
    "test_domain_volatile",
    "test_domain_acl",
    "test_domain_classify",
    "test_store_snapshot",
    "test_fs_roots",
    "test_fs_walker",
    "test_fs_excludes",
    "test_declared_dependencies",
    "test_fs_content",
    "test_cli_config_errors",
    "test_snapshot_use_case",
    "test_settings",
    "test_cli_snap",
    "test_store_diff",
    "test_cli_diff",
    "test_store_view",
    "test_cli_show",
    "test_cli_export",
    "test_e2e_workflow",
    "test_memory_bounds",
)

#: Test functions the plan names, in the plan's order.
SPEC_TEST_FUNCTIONS: Final = (
    "test_every_enum_has_the_pinned_values",
    "test_diff_category_order_is_the_reporting_order",
    "test_a_file_record_defaults_to_no_content_fields",
    "test_records_are_frozen",
    "test_records_accept_keywords_only",
    "test_store_errors_share_one_base",
    "test_added_and_deleted_have_no_changed_fields",
    "test_both_sides_missing_is_a_programming_error",
    "test_a_kind_change_wins_over_every_other_difference",
    "test_content_change_with_new_mtime_is_modified",
    "test_content_change_with_the_same_mtime_is_silent",
    "test_a_size_change_alone_counts_as_content",
    "test_hashes_are_ignored_when_not_comparable",
    "test_a_hash_is_ignored_when_one_side_was_not_hashed",
    "test_an_mtime_change_alone_is_metadata_and_not_noise",
    "test_an_atime_change_alone_is_noise",
    "test_atime_plus_ctime_is_not_noise",
    "test_a_field_outside_the_comparable_set_is_never_a_change",
    "test_a_symlink_retarget_is_content",
    "test_identical_records_are_unchanged",
    "test_a_changed_error_is_metadata",
    "test_a_self_path_is_explained_as_self",
    "test_the_parent_directory_of_a_self_path_is_self_when_only_its_times_changed",
    "test_a_parent_directory_with_a_mode_change_is_not_self",
    "test_a_file_beside_a_self_path_is_not_self",
    "test_summarise_hides_self_noise_and_volatile_by_default",
    "test_summarise_shows_a_group_when_included",
    "test_the_hidden_totals_ignore_include",
    "test_a_noise_row_inside_a_volatile_path_needs_both_groups_to_show",
    "test_a_finished_snapshot_has_the_pinned_schema",
    "test_meta_holds_exactly_the_pinned_keys",
    "test_records_round_trip_through_the_reader",
    "test_the_reader_orders_by_label_then_match_key",
    "test_a_case_insensitive_root_stores_the_folded_key",
    "test_two_names_folding_to_one_key_are_both_kept",
    "test_colliding_keys_do_not_depend_on_arrival_order",
    "test_two_entries_with_one_rel_path_are_both_kept",
    "test_the_column_tuple_matches_the_files_table",
    "test_every_connection_uses_the_small_page_cache",
    "test_a_file_name_with_uri_characters_opens",
    "test_a_missing_parent_directory_is_a_store_access_error",
    "test_an_output_that_is_a_directory_is_a_store_access_error",
    "test_text_with_a_lone_surrogate_is_stored_escaped",
    "test_the_writer_holds_nothing_per_entry",
    "test_three_names_folding_to_one_key_are_all_kept",
    "test_entries_with_one_rel_path_and_no_distinct_file_id_are_all_kept",
    "test_root_files_yields_the_stored_key",
    "test_root_counters_count_rows_and_errors",
    "test_nothing_but_the_partial_file_exists_before_finish",
    "test_only_the_snapshot_file_exists_after_finish",
    "test_abort_removes_the_partial_file_and_is_idempotent",
    "test_an_existing_output_is_refused_without_force",
    "test_force_replaces_an_existing_output",
    "test_a_text_file_is_not_a_snapshot",
    "test_a_sqlite_file_of_another_application_is_not_a_snapshot",
    "test_an_unknown_schema_version_is_refused",
    "test_the_reader_does_not_modify_the_file",
    "test_a_root_without_a_label_gets_its_normalised_path",
    "test_absolute_path_collapses_dot_segments",
    "test_absolute_path_does_not_follow_a_symlink",
    "test_ignore_case_overrides_the_platform_default",
    "test_an_explicit_label_is_kept",
    "test_posix_roots_can_see_mode_owner_and_ctime",
    "test_windows_roots_can_see_attributes_but_not_mode",
    "test_no_root_claims_signatures",
    "test_linux_reports_a_filesystem_type",
    "test_the_posix_system_root_is_slash",
    "test_windows_system_roots_are_drive_roots",
    "test_the_root_row_comes_first_and_is_a_directory",
    "test_files_directories_and_nested_entries_are_recorded_with_slash_paths",
    "test_the_walker_sets_no_content_fields",
    "test_each_item_carries_the_path_to_open",
    "test_a_symlink_loop_is_recorded_once_and_not_followed",
    "test_a_symlink_to_a_file_keeps_the_file_out_of_the_symlink_row",
    "test_an_unlistable_directory_is_a_row_with_an_error_and_the_walk_goes_on",
    "test_a_fifo_is_recorded_as_other",
    "test_posix_metadata_is_recorded",
    "test_an_undecodable_file_name_is_recorded_escaped",
    "test_a_child_of_an_undecodable_directory_has_a_name_key",
    "test_a_posix_acl_is_hashed_and_rendered",
    "test_one_file_system_records_a_foreign_directory_without_descending",
    "test_skip_keys_remove_an_entry",
    "test_pending_work_does_not_grow_with_the_file_count",
    "test_a_user_pattern_excludes_matching_files",
    "test_an_excluded_directory_is_not_descended",
    "test_a_leading_slash_anchors_at_the_root",
    "test_a_later_negation_re_includes",
    "test_the_swap_file_defaults_apply_at_the_root_only",
    "test_a_user_negation_can_undo_a_default",
    "test_the_pseudo_filesystem_rules_do_not_apply_below_slash",
    "test_gitignore_files_in_the_tree_are_not_read",
    "test_patterns_fold_case_on_a_case_insensitive_root",
    "test_the_root_itself_is_never_excluded",
    "test_sha256_is_the_default_and_matches_hashlib",
    "test_xxh3_is_the_128_bit_hex_digest",
    "test_blake3_matches_the_library",
    "test_an_empty_file_is_hashed",
    "test_a_file_larger_than_one_chunk_is_hashed_whole",
    "test_hash_none_records_disabled_but_still_reads_the_type",
    "test_a_file_over_the_limit_is_skipped_and_one_at_the_limit_is_hashed",
    "test_a_directory_record_is_returned_unchanged",
    "test_text_under_the_limit_is_kept",
    "test_text_at_the_limit_is_not_kept",
    "test_binary_content_is_never_kept",
    "test_no_text_is_kept_without_the_option",
    "test_an_unreadable_file_becomes_an_error_row",
    "test_a_vanished_file_becomes_an_error_row",
    "test_reading_leaves_the_file_times_alone",
    "test_peak_memory_does_not_grow_with_the_file_size",
    "test_the_walker_is_consumed_lazily_with_bounded_in_flight_work",
    "test_batches_never_exceed_batch_rows",
    "test_an_interrupt_in_the_walk_aborts_and_propagates",
    "test_a_failure_in_a_worker_aborts_and_propagates",
    "test_duplicate_labels_are_refused_before_any_file_is_created",
    "test_the_output_is_checked_before_any_root_is_walked",
    "test_meta_carries_the_options_and_self_paths",
    "test_snap_writes_a_snapshot_of_a_tree",
    "test_snap_json_reports_roots_and_totals",
    "test_snap_without_a_root_or_system_is_a_usage_error",
    "test_path_and_system_together_are_a_usage_error",
    "test_a_missing_output_option_is_a_usage_error",
    "test_a_root_that_is_not_a_directory_is_a_usage_error",
    "test_an_existing_output_is_refused_with_exit_1",
    "test_force_replaces_the_output",
    "test_a_label_can_be_given_with_the_path",
    "test_two_roots_with_one_label_are_a_usage_error",
    "test_an_output_given_with_dot_dot_is_still_excluded_and_warned",
    "test_a_missing_output_directory_exits_1",
    "test_a_broken_configuration_exits_78_before_anything_is_checked",
    "test_hash_choices_are_recorded",
    "test_an_unknown_hash_is_a_usage_error",
    "test_a_bad_size_is_a_usage_error",
    "test_keep_text_under_is_capped",
    "test_keep_text_under_stores_small_text_only",
    "test_exclude_patterns_reach_the_walk",
    "test_an_output_inside_the_root_warns_and_is_not_recorded",
    "test_an_output_outside_the_root_does_not_warn",
    "test_signatures_is_accepted_and_warns",
    "test_ignore_case_is_recorded_on_the_root",
    "test_system_uses_the_system_roots_port",
    "test_unreadable_entries_are_counted_and_do_not_fail_the_run",
    "test_a_bad_setting_exits_78",
    "test_only_the_snapshot_file_is_left_beside_the_output",
    "test_the_real_entry_point_returns_the_exit_code",
    "test_a_diff_has_the_pinned_schema",
    "test_diff_meta_holds_exactly_the_pinned_keys",
    "test_each_category_is_produced_by_its_own_change",
    "test_changed_lists_the_sorted_field_names",
    "test_rows_are_ordered_by_root_then_key",
    "test_a_case_insensitive_root_pairs_names_that_differ_in_case",
    "test_a_capability_on_one_side_only_is_not_comparable_and_never_a_change",
    "test_different_hash_algorithms_make_hashes_not_comparable",
    "test_an_unpaired_root_reports_all_its_entries_and_warns",
    "test_a_root_captured_with_two_case_settings_is_refused",
    "test_the_earlier_snapshot_file_is_self",
    "test_the_parent_directory_of_a_self_path_is_self_when_only_times_changed",
    "test_a_real_file_added_beside_the_snapshot_is_still_added",
    "test_volatile_is_flagged_for_a_cache_path",
    "test_a_plain_path_is_not_volatile",
    "test_an_atime_only_change_is_stored_as_noise",
    "test_the_inputs_are_not_modified",
    "test_a_diff_file_is_refused_as_an_input",
    "test_no_partial_file_is_left",
    "test_diff_reports_added_deleted_modified_and_silent",
    "test_a_touched_file_is_metadata",
    "test_a_file_replaced_by_a_directory_is_type_changed",
    "test_the_summary_counts_match_the_file",
    "test_the_first_snapshot_inside_the_tree_is_hidden_as_self",
    "test_include_all_shows_every_group",
    "test_human_output_lists_every_category",
    "test_ignore_case_snapshots_pair_renamed_paths",
    "test_colliding_names_diff_without_a_key_clash",
    "test_an_input_that_is_a_directory_is_a_usage_error",
    "test_unpaired_root_warnings_are_in_label_order",
    "test_human_summary_lines_have_the_pinned_format",
    "test_not_comparable_lists_capabilities_sorted_then_content_hash",
    "test_self_keys_follow_each_root_s_case_setting",
    "test_a_missing_input_is_a_usage_error",
    "test_a_non_snapshot_input_exits_1",
    "test_an_existing_output_exits_1",
    "test_unpaired_roots_warn",
    "test_the_kind_is_read_from_the_file_not_its_name",
    "test_a_snapshot_row_has_exactly_the_pinned_keys",
    "test_a_diff_row_has_exactly_the_pinned_keys",
    "test_changed_is_a_list_and_flags_are_integers",
    "test_hidden_groups_are_filtered_unless_included",
    "test_category_filter_keeps_only_those_categories",
    "test_the_path_glob_crosses_directories",
    "test_the_path_glob_folds_case_on_a_case_insensitive_root",
    "test_a_backslash_glob_matches_a_slash_path",
    "test_all_rows_ignores_every_filter",
    "test_a_foreign_file_is_refused",
    "test_show_lists_a_snapshot",
    "test_show_lists_a_diff_with_changed_fields",
    "test_limit_cuts_the_rows_but_not_the_total",
    "test_json_rows_parse_and_match_the_file",
    "test_category_on_a_snapshot_is_a_usage_error",
    "test_include_on_a_snapshot_is_a_usage_error",
    "test_an_unknown_category_is_a_usage_error",
    "test_limit_zero_is_a_usage_error",
    "test_a_control_character_in_a_name_is_escaped_in_human_output",
    "test_a_non_store_file_exits_1",
    "test_a_missing_file_is_a_usage_error",
    "test_show_runs_when_the_configuration_cannot_be_loaded",
    "test_json_output_with_no_rows_is_still_one_document",
    "test_a_directory_argument_is_a_usage_error",
    "test_emit_rows_passes_a_failure_from_the_row_source_on",
    "test_csv_starts_with_a_bom_and_the_pinned_header",
    "test_csv_records_end_with_crlf",
    "test_csv_round_trips_through_the_csv_module",
    "test_csv_neutralises_a_formula_like_name",
    "test_jsonl_has_no_bom_one_object_per_line_and_real_types",
    "test_jsonl_does_not_prefix_formula_like_names",
    "test_hidden_rows_are_exported",
    "test_text_content_is_never_exported",
    "test_export_runs_when_the_configuration_cannot_be_loaded",
    "test_an_existing_output_exits_1_and_is_unchanged",
    "test_force_overwrites",
    "test_a_missing_format_is_a_usage_error",
    "test_an_unknown_format_is_a_usage_error",
    "test_export_json_reports_the_row_count",
    "test_the_whole_workflow_through_the_module_entry_point",
    "test_every_category_has_a_negative_control",
    "test_snapshots_of_one_tree_under_two_spellings_pair",
    "test_a_label_pairs_two_different_directories",
    "test_snap_peak_memory_is_flat_across_tree_sizes",
    "test_diff_peak_memory_is_flat_across_tree_sizes",
    "test_show_and_export_peak_memory_is_flat_across_diff_sizes",
    "test_the_probe_measures_the_command_not_the_test_process",
)

#: Plan-named tests whose behaviour departed, mapped to the test that pins what the code does.
REPLACED: Final = {
    "test_self_keys_follow_each_root_s_case_setting": (
        "test_an_own_entry_counts_in_its_own_root_and_by_its_exact_name"
    ),
    "test_the_root_row_comes_first_and_is_a_directory": (
        "test_a_directory_row_follows_its_own_entries_and_precedes_its_subdirectories"
    ),
    "test_skip_keys_remove_an_entry": "test_skip_paths_remove_an_entry",
    "test_two_entries_with_one_rel_path_are_both_kept": (
        "test_a_name_listed_twice_keeps_the_later_row_that_could_be_read"
    ),
}

#: Plan-named tests kept under their name whose assertion follows a stated departure.
REWRITTEN: Final = (
    "test_a_self_path_is_explained_as_self",
    "test_the_parent_directory_of_a_self_path_is_self_when_only_its_times_changed",
    "test_a_parent_directory_with_a_mode_change_is_not_self",
    "test_a_file_beside_a_self_path_is_not_self",
    "test_records_round_trip_through_the_reader",
    "test_a_missing_parent_directory_is_a_store_access_error",
    "test_nothing_but_the_partial_file_exists_before_finish",
    "test_meta_carries_the_options_and_self_paths",
    "test_an_output_inside_the_root_warns_and_is_not_recorded",
    "test_two_names_folding_to_one_key_are_both_kept",
    "test_colliding_keys_do_not_depend_on_arrival_order",
    "test_three_names_folding_to_one_key_are_all_kept",
    "test_entries_with_one_rel_path_and_no_distinct_file_id_are_all_kept",
    "test_root_files_yields_the_stored_key",
    "test_an_unknown_schema_version_is_refused",
    "test_colliding_names_diff_without_a_key_clash",
    "test_a_case_insensitive_root_pairs_names_that_differ_in_case",
)


def _test_function_names() -> set[str]:
    names: set[str] = set()
    for path in _TESTS_DIR.rglob("test_*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names.update(
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
        )
    return names


def _departures_section() -> str:
    text = _MODULE_REFERENCE.read_text(encoding="utf-8")
    start = text.find(_DEPARTURES_HEADING)
    if start == -1:
        return ""
    end = text.find("\n## ", start + len(_DEPARTURES_HEADING))
    return text[start:] if end == -1 else text[start:end]


@pytest.mark.os_agnostic
def test_every_plan_named_test_module_exists() -> None:
    missing = [name for name in SPEC_TEST_MODULES if not (_TESTS_DIR / f"{name}.py").is_file()]
    assert missing == []


@pytest.mark.os_agnostic
def test_every_plan_named_test_exists_unless_its_replacement_is_listed() -> None:
    present = _test_function_names()
    missing = [name for name in SPEC_TEST_FUNCTIONS if name not in present and name not in REPLACED]
    assert missing == []


@pytest.mark.os_agnostic
def test_a_replaced_test_is_gone_and_its_replacement_exists() -> None:
    present = _test_function_names()
    assert sorted(name for name in REPLACED if name in present) == []
    assert sorted(new for new in REPLACED.values() if new not in present) == []
    assert set(REPLACED) <= set(SPEC_TEST_FUNCTIONS)
    assert set(REWRITTEN) <= present & set(SPEC_TEST_FUNCTIONS)


@pytest.mark.os_agnostic
def test_every_replaced_or_rewritten_test_is_named_in_the_departures_section() -> None:
    section = _departures_section()
    named = [*REPLACED, *REPLACED.values(), *REWRITTEN]
    assert [name for name in named if f"`{name}`" not in section] == []
