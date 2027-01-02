// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// One line per skill for people browsing /hub. A skill's own description in
// SKILL.md tells the agent when to use it, so it is long and stays as it is.
const SUMMARIES: Record<string, string> = {
  'analyze-recording': 'Turns a lecture, podcast or online video into a timestamped transcript you can ask about.',
  automations: 'Sets up reminders, alerts and scheduled summaries.',
  'browser-pane': 'Takes screenshots and checks web pages in the browser beside a desktop chat.',
  calculators: 'Shows a tip or loan calculator.',
  calendar: 'Reads and changes your Google or Outlook calendar, with your approval.',
  'check-in': 'Follows up on what you said you would do last time.',
  coding: 'Fixes bugs, adds features and explains code in your project.',
  'daily-brief': 'Combines news, topics you follow and your open items in one short briefing.',
  'data-explore': 'Answers questions about messy spreadsheets and CSV files.',
  dictation: 'Turns a document into an audio file you can listen to.',
  'document-brief': 'Answers questions about a document or folder, with quotes from the source.',
  'file-ops': 'Finds, reads and edits files, and asks before anything destructive.',
  'github-triage': 'Answers questions about GitHub issues, pull requests and builds.',
  guides: 'Shows a recipe, workout, checklist or trip plan as an interactive card.',
  'image-gen': 'Makes an image from a description, on your PC.',
  'inbox-triage': 'Sorts your new email and shows what needs you.',
  'log-triage': 'Finds what went wrong in log files.',
  'meeting-actions': 'Lists the action items in meeting notes, with owners and due dates.',
  'music-gen': 'Makes music and sound effects on your PC.',
  'office-docs': 'Creates and edits Excel and Word files.',
  'price-watch': 'Checks a product page and tells you about a new lowest price.',
  recommendations: 'Suggests films, books, games, restaurants or gear based on what you like.',
  'report-from-sources': 'Builds a report from your own documents and spreadsheets, and checks its figures.',
  'research-report': 'Researches a topic on the web and writes a report with sources.',
  'rss-digest': 'Summarizes the newest posts from an RSS or Atom feed.',
  'send-email': 'Drafts and sends email from Gmail or Outlook, once you approve the message.',
  'slide-decks': 'Builds and checks PowerPoint decks.',
  'source-watch': 'Checks a web page or feed and tells you what is new.',
  summarize: 'Summarizes a document, meeting transcript or email.',
  'transcribe-meeting': 'Turns a meeting recording into a transcript with decisions and action items.',
};

/** The short line for a skill, or the first sentence of its own description. */
export function skillSummary(id: string, description: string): string {
  return SUMMARIES[id] ?? description.split(/(?<=[.!?])\s/)[0];
}

export const SUMMARIZED_SKILLS = Object.keys(SUMMARIES);
