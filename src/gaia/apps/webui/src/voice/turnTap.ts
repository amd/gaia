// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The desktop's voice turn tap: the shared core, with the chat's step builder. */

import type { StreamCallbacks } from '../services/api';
import { classifyChatError } from '../utils/streamErrors';
import { agentEventToStep } from '../utils/streamSteps';
import { VoiceTurnTap as VoiceTurnTapCore, type TurnTapOutput } from './turnTap.core';

export type { TurnOutcome, TurnTapOutput } from './turnTap.core';

export class VoiceTurnTap extends VoiceTurnTapCore {
    constructor(out: TurnTapOutput) {
        super(out, agentEventToStep);
    }
}

/** The chat view's own callbacks, with the tap listening alongside. */
export function withVoiceTap(callbacks: StreamCallbacks, tap: VoiceTurnTap): StreamCallbacks {
    return {
        ...callbacks,
        onChunk: (event) => { callbacks.onChunk(event); tap.chunk(event); },
        onAgentEvent: (event) => { callbacks.onAgentEvent(event); tap.agentEvent(event); },
        onDone: (event) => { callbacks.onDone(event); tap.done(event); },
        onError: (err) => { callbacks.onError(err); tap.error(classifyChatError(err).text); },
    };
}
