// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Accounts (#10108): several GAIAs on one PC, one open at a time. */

export type AccountRole = 'admin' | 'guest';

/** What a guest may do; the administrator has every one. */
export interface AccountRestrictions {
    full_access: boolean;
    internet: boolean;
    cloud_models: boolean;
    connectors: boolean;
    skill_installs: boolean;
}

export type RestrictionKey = keyof AccountRestrictions;

export const RESTRICTION_KEYS: readonly RestrictionKey[] = [
    'full_access', 'internet', 'cloud_models', 'connectors', 'skill_installs',
];

/** Counts the switcher shows of an account that isn't open: never any content. */
export interface AccountStatus {
    running: boolean;
    busy: boolean;
    needs_approval: number;
    reminders: number;
}

/** What every account may see of another: name and avatar. */
export interface AccountSummary {
    id: string;
    name: string;
    color: string;
    role: AccountRole;
    has_lock: boolean;
    order: number;
    last_used_at: number | null;
    status?: AccountStatus;
    /** Settings → Accounts only (administrator). */
    storage_bytes?: number;
    restrictions?: AccountRestrictions;
}

export interface AccountsList {
    enabled: boolean;
    current_id: string | null;
    is_admin?: boolean;
    accounts: AccountSummary[];
    colors?: string[];
    idle_lock_choices?: number[];
}

export type LockKind = 'pin' | 'passphrase';

/** The open account, as its own backend describes it. */
export interface CurrentAccount extends AccountSummary {
    locked: boolean;
    idle_lock_minutes: number;
    pin_reset_notice: boolean;
    lock_kind: LockKind | null;
    restrictions: AccountRestrictions;
    has_guests: boolean;
    welcome_pending: boolean;
    legacy_keyring: boolean;
    ui_preferences: { locale?: string; theme?: string };
}

/** Where the window goes to open an account. */
export interface OpenedAccount {
    account_id: string;
    port: number;
    url: string;
}

export interface NewAccountRequest {
    name: string;
    color?: string;
    restrictions?: Partial<AccountRestrictions>;
    lock?: { kind: LockKind; secret: string };
    admin_lock?: { kind: LockKind; secret: string };
    copy_preferences_from?: string;
    ui_preferences?: { locale?: string; theme?: string };
}

export interface NewAccountResult {
    account: AccountSummary;
    /** Preferences that fell back to an allowed one: full_access, network_policy, model. */
    fallbacks: string[];
}
