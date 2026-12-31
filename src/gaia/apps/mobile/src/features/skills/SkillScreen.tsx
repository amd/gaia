// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import type { SkillAccess, SkillActivityLine, SkillSortedCommand } from '@webui/types/api.gen';

import { GaiaApiError } from '@/api/errors';
import type { SkillLevel, SkillsClient } from '@/api/skills';
import { skillKeys, useSkillAccess, useSkillActivity, useSkillsClient, useSkillSetup } from '@/data';
import { SettingsHeader } from '@/features/settings/SettingsHeader';
import { dateLocale, describeError, useT } from '@/i18n/useT';
import { Button, Card, ChoiceList, Disclosure, Icon, LoadingState, Notice, Row, Screen, SegmentedControl, Stack, Switch, Text } from '@/ui';
import { Check, X } from '@/ui/icons';

import { openSkill } from './openSkill';
import { Commands, ConfirmSheet, Section, SkillStatusMark } from './parts';
import { SkillSetupSteps } from './SkillSetupSteps';
import { CHECK_LABEL, isSignIn, LEVEL_NOTE, levelOptions, LEVELS, OUTCOME, wantsSetup, whyText } from './skillText';
import { trySkill } from './trySkill';
import { useWork } from './useWork';

/** Lines of the activity list shown before "Show all". */
const FEW = 5;

type Ask = { kind: 'write' } | { kind: 'read'; command: SkillSortedCommand } | { kind: 'remove' };

function ActivityLine({ line }: { line: SkillActivityLine }) {
    const t = useT();
    const outcome = OUTCOME[line.outcome];
    const text = line.text || line.action;
    return (
        <Stack>
            <Text role="caption" tone="muted">
                {new Intl.DateTimeFormat(dateLocale(t), { dateStyle: 'short', timeStyle: 'short' }).format(new Date(line.at))}
            </Text>
            <Text role="label" dir="auto">
                {outcome ? `${t(outcome)}: ${text}` : text}
                {line.kind === 'setting' && line.by && line.by !== 'desktop' ? ` · ${t('skill.activity.fromPhone')}` : ''}
            </Text>
        </Stack>
    );
}

const KIND_LABEL = { read: 'skill.can.read', change: 'skill.can.change', irreversible: 'skill.can.irreversible' } as const;

/** One added skill: whether it works, what it may do, what it did, and its setup. */
export function SkillScreen({ name, setupFirst, onClose }: { name: string; setupFirst: boolean; onClose(): void }) {
    const t = useT();
    const queryClient = useQueryClient();
    const skills = useSkillsClient();
    const { setup, error: setupError, act } = useSkillSetup(name);
    const accessQuery = useSkillAccess(name);
    const activityQuery = useSkillActivity(name);
    const { busy, error, setError, run } = useWork();
    const [ask, setAsk] = useState<Ask | null>(null);
    const [all, setAll] = useState(false);
    const [showCommands, setShowCommands] = useState(false);

    const access = accessQuery.data;
    const checking = access?.safety.why === 'running';
    const lines = activityQuery.data ?? [];
    const readError = accessQuery.error ?? activityQuery.error;

    const refresh = () => Promise.all([skillKeys.added, skillKeys.activity(name)].map((queryKey) => queryClient.invalidateQueries({ queryKey })));

    /** Runs a change, then shows what the PC now says. */
    const apply = async (request: (client: SkillsClient) => Promise<SkillAccess>) => {
        await run(async () => {
            const next = await request(skills());
            await queryClient.cancelQueries({ queryKey: skillKeys.access(name) });
            queryClient.setQueryData(skillKeys.access(name), next);
            await refresh();
        });
        setAsk(null);
    };

    const setLevel = (level: SkillLevel) => {
        if (level === access?.level) return;
        if (level === 'read-write') setAsk({ kind: 'write' });
        else void apply((c) => c.setLevel(name, level));
    };

    const trust = () =>
        run(async () => {
            const result = await skills().trustCode(name);
            if (!result.trusted && result.verdict !== 'CHECKING') setError(result.reason || result.findings.join(' '));
            await queryClient.invalidateQueries({ queryKey: skillKeys.all });
        });

    const remove = async () => {
        const gone = await run(async () => {
            try {
                await skills().remove(name);
            } catch (err) {
                // Already removed on the PC.
                if (!(err instanceof GaiaApiError && err.status === 404)) throw err;
            }
        });
        setAsk(null);
        if (!gone) return;
        void queryClient.invalidateQueries({ queryKey: skillKeys.added });
        onClose();
    };

    const header = <SettingsHeader title={name} backLabel={t('setup.back')} onBack={onClose} />;
    if (!setup) {
        return (
            <Screen scroll header={header}>
                {setupError ? (
                    <Stack padding="lg">
                        <Notice tone="danger" message={setupError} action={{ label: t('msg.tryAgain'), onPress: () => void act('look') }} testID="skill-error" />
                    </Stack>
                ) : (
                    <LoadingState />
                )}
            </Screen>
        );
    }

    const level = access?.level || null;
    const LevelPicker = level ? SegmentedControl : ChoiceList;
    const live = setup.steps.some((s) => s.live);
    const stepsFirst = setupFirst || wantsSetup(setup.status) || live;
    const signedIn = setup.steps.some((s) => isSignIn(s) && s.state === 'done');
    const shownError = error ?? setupError ?? (readError ? describeError(readError, t) : null);
    const steps = setup.steps.length > 0 && (
        <Card>
            <Section title={t('skill.setup.title')}>
                <SkillSetupSteps setup={setup} act={act} onOpenSkill={(other) => openSkill(other, true)} />
            </Section>
        </Card>
    );

    return (
        <Screen scroll keyboard="avoid" header={header}>
            <Stack gap="lg" padding="lg">
                <Row justify="between" gap="md">
                    <SkillStatusMark status={setup.status} />
                    {setup.status !== 'off' && !wantsSetup(setup.status) ? (
                        <Button label={t('skill.checkAgain')} variant="secondary" size="sm" disabled={live} onPress={() => void act('test')} testID="skill-check-again" />
                    ) : null}
                </Row>
                {shownError ? <Notice tone="danger" message={shownError} testID="skill-error" /> : null}
                {access && !access.code_on ? (
                    <Stack gap="sm">
                        <Notice
                            tone="warning"
                            role="note"
                            message={[t('skill.scriptsOff'), access.safety.why && whyText(access.safety.why, access.safety.detail, t)].filter(Boolean).join(' ')}
                        />
                        <Button label={t('skill.checkScripts')} variant="secondary" full wrap busy={busy} disabled={checking} onPress={() => void trust()} testID="skill-check-scripts" />
                    </Stack>
                ) : null}
                {stepsFirst ? steps : null}
                {setup.health.checks.length > 0 ? (
                    <Section title={t('skill.health')}>
                        {setup.health.checks.map((c) => (
                            <Row key={c.id} gap="sm" align="start">
                                <Icon icon={c.ok ? Check : X} size="sm" tone={c.ok ? 'success' : 'danger'} />
                                <Stack flex={1}>
                                    <Text role="label" dir="auto">
                                        {t(CHECK_LABEL[c.id] ?? 'skill.check.test')}
                                        {c.detail ? `: ${c.detail}` : ''}
                                    </Text>
                                </Stack>
                            </Row>
                        ))}
                    </Section>
                ) : null}
                {access ? (
                    <Section title={t('skill.level.title')}>
                        {/* The segments always mark one as picked, which is wrong for a skill nobody set. */}
                        <LevelPicker
                            options={levelOptions(LEVELS, t)}
                            value={level ?? ''}
                            onChange={(l) => setLevel(l as SkillLevel)}
                            accessibilityLabel={t('skill.level.title')}
                            testID="skill-level"
                        />
                        <Text role="label" tone="secondary">
                            {t(level ? LEVEL_NOTE[level] : 'skill.level.unset')}
                        </Text>
                    </Section>
                ) : null}
                {access && access.always_run.length > 0 ? (
                    <Section title={t('skill.always.title')}>
                        {access.always_run.map((a) => {
                            const label = a.all_changes ? t('skill.always.all') : a.label || a.action;
                            return (
                                <Row key={a.action || 'all'} gap="md" justify="between">
                                    <Stack flex={1}>
                                        <Text role="label" dir="auto">
                                            {label}
                                        </Text>
                                    </Stack>
                                    <Button
                                        label={t('skill.always.askAgain')}
                                        accessibilityLabel={t('skill.always.askAgainAria', { action: label })}
                                        variant="secondary"
                                        size="sm"
                                        disabled={busy}
                                        onPress={() => void apply((c) => c.dropAlwaysRun(name, a.action, a.all_changes))}
                                        testID={`ask-again-${a.action || 'all'}`}
                                    />
                                </Row>
                            );
                        })}
                    </Section>
                ) : null}
                {access && access.commands.length > 0 ? (
                    <Disclosure boxed title={t('skill.can.title')} open={showCommands} onToggle={() => setShowCommands((v) => !v)} headerTestID="skill-commands">
                        <Stack gap="md">
                            {access.commands.map((c) => (
                                <Stack key={c.id} gap="xs">
                                    <Text role="label" weight="medium" dir="auto">
                                        {c.label || c.id}
                                    </Text>
                                    <Text role="caption" tone="secondary">
                                        {t(KIND_LABEL[c.kind])}
                                    </Text>
                                    <Commands lines={[c.command]} />
                                    <Button
                                        label={t(c.kind === 'read' ? 'skill.can.isChange' : 'skill.can.isRead')}
                                        variant="secondary"
                                        size="sm"
                                        wrap
                                        disabled={busy}
                                        onPress={() => (c.kind === 'read' ? void apply((client) => client.sortCommand(name, c.id, 'change')) : setAsk({ kind: 'read', command: c }))}
                                        testID={`sort-${c.id}`}
                                    />
                                </Stack>
                            ))}
                        </Stack>
                    </Disclosure>
                ) : null}
                {access && access.overlaps.length > 0 ? (
                    <Switch
                        label={t('skill.useInstead', { names: access.overlaps.join(', ') })}
                        value={access.used_instead}
                        disabled={busy}
                        onValueChange={(on) => void apply((c) => c.useInstead(name, on))}
                        testID="skill-use-instead"
                    />
                ) : null}
                {stepsFirst ? null : steps}
                {lines.length > 0 ? (
                    <Section title={t('skill.activity.title')}>
                        {(all ? lines : lines.slice(0, FEW)).map((line, i) => (
                            <ActivityLine key={`${line.at}-${i}`} line={line} />
                        ))}
                        {lines.length > FEW ? (
                            <Button label={t(all ? 'settings.skills.less' : 'skill.activity.all')} variant="ghost" size="sm" onPress={() => setAll((v) => !v)} testID="skill-activity-all" />
                        ) : null}
                    </Section>
                ) : null}
                <Stack gap="sm">
                    <Button
                        label={t('settings.skills.try')}
                        full
                        wrap
                        disabled={level === 'off' || wantsSetup(setup.status)}
                        onPress={() => trySkill(name, t)}
                        testID="skill-try"
                    />
                    {signedIn ? <Button label={t('skill.disconnect')} variant="secondary" full wrap disabled={busy} onPress={() => void act('disconnect')} testID="skill-sign-out" /> : null}
                    <Button label={t('settings.skills.remove')} variant="danger" full wrap disabled={busy} onPress={() => setAsk({ kind: 'remove' })} testID="skill-remove" />
                </Stack>
            </Stack>
            {ask?.kind === 'write' ? (
                <ConfirmSheet
                    title={t('skill.confirm.writeTitle', { name })}
                    confirmLabel={t('skill.confirm.write')}
                    cancelLabel={t('settings.skills.link.cancel')}
                    busy={busy}
                    onCancel={() => setAsk(null)}
                    onConfirm={() => void apply((c) => c.setLevel(name, 'read-write', true))}
                >
                    <Text>{t('skill.confirm.writeBody')}</Text>
                </ConfirmSheet>
            ) : null}
            {ask?.kind === 'read' ? (
                <ConfirmSheet
                    title={t('skill.confirm.readTitle')}
                    confirmLabel={t('skill.can.isRead')}
                    cancelLabel={t('settings.skills.link.cancel')}
                    busy={busy}
                    onCancel={() => setAsk(null)}
                    onConfirm={() => void apply((c) => c.sortCommand(name, ask.command.id, 'read', true))}
                >
                    <Text>{t('skill.confirm.readBody')}</Text>
                    <Commands lines={[ask.command.command]} />
                </ConfirmSheet>
            ) : null}
            {ask?.kind === 'remove' ? (
                <ConfirmSheet
                    title={t('settings.skills.removeTitle', { name })}
                    confirmLabel={t('settings.skills.remove')}
                    cancelLabel={t('settings.skills.keep')}
                    danger
                    busy={busy}
                    onCancel={() => setAsk(null)}
                    onConfirm={() => void remove()}
                >
                    <Text>{t('skill.confirm.removeBody')}</Text>
                </ConfirmSheet>
            ) : null}
        </Screen>
    );
}
