// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import type { StyleProp, ViewStyle } from 'react-native';
import { EnterView } from './EnterView';

export interface SwapProps {
    /** Whatever identifies the content (a status, a loaded flag); when it changes the old content fades out as the new fades in. */
    keyed: string | number | boolean;
    style?: StyleProp<ViewStyle>;
    children?: ReactNode;
}

/** Cross-fades between contents, e.g. a skeleton turning into the loaded content or one status line replacing another. */
export function Swap({ keyed, style, children }: SwapProps) {
    return (
        <EnterView key={String(keyed)} style={style}>
            {children}
        </EnterView>
    );
}
