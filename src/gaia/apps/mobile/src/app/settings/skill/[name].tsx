// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLocalSearchParams, useRouter } from 'expo-router';

import { SkillScreen } from '@/features/skills/SkillScreen';

export default function Skill() {
    const router = useRouter();
    const { name, setup } = useLocalSearchParams<{ name: string; setup?: string }>();
    const close = () => (router.canGoBack() ? router.back() : router.replace({ pathname: '/settings/[section]', params: { section: 'skills' } }));
    return <SkillScreen key={name} name={name} setupFirst={setup === '1'} onClose={close} />;
}
