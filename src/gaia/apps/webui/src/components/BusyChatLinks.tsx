// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import type { BusyChat } from './setup/AgentChoice';
import './BusyChatLinks.css';

/** One button per chat that blocks a switch, so the person can go answer or stop it. */
export function BusyChatLinks({ chats, onOpened }: { chats: BusyChat[]; onOpened: () => void }) {
    const t = useT();
    const setCurrentSession = useChatStore((s) => s.setCurrentSession);
    const setMessages = useChatStore((s) => s.setMessages);
    if (chats.length === 0) return null;
    return (
        <ul className="busy-chat-links">
            {chats.map((chat) => (
                <li key={chat.id}>
                    <button
                        type="button"
                        className="busy-chat-link"
                        onClick={() => {
                            setCurrentSession(chat.id);
                            setMessages([]);
                            onOpened();
                        }}
                    >
                        {t('setup.agent.openBusyChat', { title: chat.title || t('docs.untitledChat') })}
                    </button>
                </li>
            ))}
        </ul>
    );
}
