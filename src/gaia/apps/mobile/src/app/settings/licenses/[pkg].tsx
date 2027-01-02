// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLocalSearchParams } from 'expo-router';

import { LicenseDetailScreen } from '@/features/about/LicenseDetailScreen';

export default function LicenseDetail() {
    const { pkg } = useLocalSearchParams<{ pkg: string }>();
    return <LicenseDetailScreen id={String(pkg)} />;
}
