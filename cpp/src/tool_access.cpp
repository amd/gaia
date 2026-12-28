// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/tool_access.h"

#include <set>

namespace gaia {

std::optional<ToolAccess> toolAccess(const std::string& tool, const json& args) {
    static const std::set<std::string> reads = {
        "analyze_data_file", "analyze_image", "app_help", "browser_back", "browser_batch", "browser_find",
        "browser_open", "browser_scroll", "browser_sessions", "browser_snapshot", "browser_tabs",
        "browser_wait_for_login", "check_cli_setup", "check_mailbox_access", "engineering_status", "env_inspect",
        "file_read", "file_search", "gaia_fix_status", "get_generation_history", "get_index_status",
        "get_mcp_prompt", "get_shell_state", "get_system_info", "get_thread", "git_diff", "git_log", "git_show",
        "git_status", "index_codebase", "index_document", "list_audio_generation_models", "list_automations",
        "find_and_read", "inspect_learned_skills", "inspect_learning_prompt", "learned_tool", "run_learned_workflow",
        "list_connected_mailboxes", "list_files", "list_inbox", "list_indexed_documents", "list_mail_folders",
        "list_mcp_prompts", "list_mcp_resources", "list_sd_models", "list_skill_suggestions", "list_skills",
        "list_tables", "list_waiting_on_you", "list_windows", "load_skill", "query_data", "query_documents",
        "read_clipboard", "read_email", "read_mcp_resource", "read_tool_output", "recall", "search_code",
        "search_documentation", "search_email", "search_past_conversations", "search_skill_hub", "search_tools",
        "skill_status", "summarize_document", "take_screenshot", "transcribe_audio", "web_fetch", "web_search",
    };
    static const std::set<std::string> changes = {
        "add_watch_directory", "analyze_transcript", "append_engineering_context", "approve_engineering_code",
        "bash_execute", "browser_browse", "browser_click", "browser_login", "browser_type", "browser_upload",
        "build_transform", "call_tool", "capture_skill", "clear_code_index", "create_automation", "create_table", "delegate_task",
        "dictate_document", "dismiss_skill_suggestion", "download_file", "drop_table", "edit_automation",
        "edit_image", "edit_learned_tool", "edit_learning_prompt", "export_transcript", "file_edit", "file_write", "forget", "forget_everything",
        "generate_3d_model", "generate_image", "generate_music", "generate_sound_effect", "insert_data",
        "install_cli", "install_skill", "notify_desktop", "open_engineering_app", "open_url", "pause_automation",
        "refine_transcript", "remember", "remember_skill_lesson", "remove_automation", "remove_skill",
        "request_user_input", "reset_shell_session", "resume_automation", "review_skill_suggestion",
        "revoke_engineering_context", "run_script", "run_skill_tool", "set_loop_state", "share_engineering_context",
        "sign_in_cli", "sleep", "start_gaia_fix", "text_to_speech", "transcribe_media", "undo_skill_changes",
        "unload_skill", "update_memory", "update_plan", "upscale_image", "wait_for_condition", "write_clipboard",
    };
    if (tool == "bookmark") {
        const bool lists = args.is_object() &&
                           (!args.contains("action") || args["action"].is_null() || args["action"] == "list");
        return lists ? ToolAccess::Read : ToolAccess::Change;
    }
    if (reads.count(tool)) return ToolAccess::Read;
    if (changes.count(tool)) return ToolAccess::Change;
    return std::nullopt;
}

}  // namespace gaia
