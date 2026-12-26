// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
    Wrench,
    Eye,
    MousePointer2,
    ListChecks,
    Search,
    FileText,
    Terminal,
    BookOpen,
    Database,
    FolderOpen,
    BarChart3,
    Globe,
    FileEdit,
    Brain,
    MessageCircleQuestionMark,
    Sparkles,
    Link,
    AudioLines,
    Captions,
    Image as ImageIcon,
    Bell,
    Calculator,
    Clock,
    type LucideIcon,
} from 'lucide-react';
import type { AgentStep } from '../types';
import { isMessageKey, type MessageKey } from '../i18n/registry';
import { bareToolName, desktopVisualRead, getToolLabels, type ToolLabels } from '../utils/agentActivity.core';

export interface ToolMeta extends ToolLabels {
    icon: LucideIcon;
}

/** Each known tool's icon; its labels are `tool.<name>.done` / `.active` in src/i18n/locales. */
type ActivityTool = {
    [K in MessageKey]: K extends `tool.${infer Name}.done` ? (`tool.${Name}.active` extends MessageKey ? Name : never) : never;
}[MessageKey];

const TOOL_ICON: Record<string, LucideIcon> = {
    pc_app: MousePointer2,
    // File operations
    search_file: Search,
    search_files: Search,
    search_file_content: Search,
    search_directory: Search,
    read_file: FileText,
    write_file: FileEdit,
    get_file_info: FileText,
    browse_directory: FolderOpen,
    list_directory: FolderOpen,
    list_recent_files: FolderOpen,
    analyze_data_file: BarChart3,
    // Shell & code
    run_shell_command: Terminal,
    read_terminal: Terminal,
    send_terminal_input: Terminal,
    stop_terminal_command: Terminal,
    run_python: Terminal,
    execute_python_file: Terminal,
    // Images
    analyze_image: ImageIcon,
    answer_question_about_image: ImageIcon,
    generate_image: ImageIcon,
    edit_image: ImageIcon,
    upscale_image: ImageIcon,
    generate_3d_model: ImageIcon,
    take_screenshot: ImageIcon,
    // RAG & documents
    query_documents: BookOpen,
    query_specific_file: BookOpen,
    search_indexed_chunks: BookOpen,
    evaluate_retrieval: BookOpen,
    index_document: Database,
    index_documents: Database,
    index_directory: Database,
    list_indexed_documents: Database,
    summarize_document: FileText,
    dump_document: FileText,
    rag_status: Database,
    add_watch_directory: FolderOpen,
    // Recordings
    transcribe_media: AudioLines,
    refine_transcript: FileText,
    analyze_transcript: ListChecks,
    export_transcript: Captions,
    // Web
    web_search: Globe,
    search_web: Globe,
    fetch_page: Link,
    fetch_webpage: Link,
    // GAIA agent: files, memory, questions
    find_files: Search,
    edit_file: FileEdit,
    recall: Brain,
    remember: Brain,
    update_memory: Brain,
    forget: Brain,
    forget_everything: Brain,
    search_past_conversations: Brain,
    request_user_input: MessageCircleQuestionMark,
    // Skills
    load_skill: Sparkles,
    use_skill: Sparkles,
    unload_skill: Sparkles,
    list_skills: Sparkles,
    search_skill_hub: Sparkles,
    install_skill: Sparkles,
    capture_skill: Sparkles,
    remove_skill: Sparkles,
    skill_status: Sparkles,
    // Cards from the bundled guides and calculators skills
    show_recipe: BookOpen,
    show_workout: ListChecks,
    show_how_to: BookOpen,
    show_checklist: ListChecks,
    show_itinerary: BookOpen,
    show_tip_calculator: Calculator,
    show_loan_calculator: Calculator,
    // Automations
    list_automations: Clock,
    create_automation: Bell,
    edit_automation: Clock,
    pause_automation: Clock,
    resume_automation: Clock,
    remove_automation: Clock,
} satisfies Partial<Record<ActivityTool, LucideIcon>>;

// A tool added here without its labels would show a raw key; say so at load instead.
for (const name of Object.keys(TOOL_ICON)) {
    if (!isMessageKey(`tool.${name}.done`) || !isMessageKey(`tool.${name}.active`)) {
        throw new Error(`AgentActivity: tool "${name}" has an icon but no tool.${name}.done/.active labels in src/i18n/locales/en.ts.`);
    }
}

export function getToolMeta(toolName?: string, mcp?: Pick<AgentStep, 'mcpServerLabel' | 'mcpTool' | 'detail'>): ToolMeta {
    const bare = toolName ? bareToolName(toolName) : undefined;
    const icon = bare === 'pc_app' && desktopVisualRead(mcp?.detail) ? Eye
        : toolName?.startsWith('mcp_gaia-computer_') ? MousePointer2
        : toolName?.startsWith('mcp_') ? Globe
        : bare && Object.prototype.hasOwnProperty.call(TOOL_ICON, bare) ? TOOL_ICON[bare] : Wrench;
    return { ...getToolLabels(toolName, mcp), icon };
}
