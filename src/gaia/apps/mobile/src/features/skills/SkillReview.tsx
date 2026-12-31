// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';

import { isolate } from '@webui/i18n/registry';
import type { SkillLinkAddResponse, SkillLinkEntry, SkillLinkPreviewResponse, SkillSafety } from '@webui/types/api.gen';

import type { SkillFile } from '@/api/skills';
import { useSkillsClient } from '@/data';
import { describeError, useT } from '@/i18n/useT';
import { Button, Card, ChoiceList, Disclosure, Notice, Row, Spinner, Stack, Text } from '@/ui';

import { Commands } from './parts';
import { addable, addLabel, checking, elsewhere, firstPicks, reviewSentence, whyText } from './skillText';
import { useWork } from './useWork';

export const CHECK_POLL_MS = 1500;

function SafetyLine({ skill }: { skill: SkillLinkEntry }) {
    const t = useT();
    const safety = skill.safety;
    if (!safety) return null;
    const running = safety.why === 'running';
    const text =
        (safety.result === 'passed' ? t('skill.safety.passed') : whyText(safety.why, safety.detail, t)) +
        (safety.result === 'review' && skill.has_code ? ` ${t(running ? 'skill.safety.scriptsWait' : 'skill.safety.scriptsOff')}` : '');
    if (running) {
        return (
            <Row gap="sm">
                <Spinner size="sm" />
                <Stack flex={1}>
                    <Text role="label" tone="secondary">
                        {text}
                    </Text>
                </Stack>
            </Row>
        );
    }
    return <Notice tone={safety.result === 'passed' ? 'success' : safety.result === 'blocked' ? 'danger' : 'warning'} role="status" message={text} testID="skill-safety" />;
}

function CommandGroup({ title, commands }: { title: string; commands: SkillSafety['commands'] }) {
    if (commands.length === 0) return null;
    return (
        <Stack gap="xs">
            <Text role="label" weight="semibold">
                {title}
            </Text>
            {commands.map((c) => (
                <Stack key={c.id} gap="xs">
                    <Text role="label" dir="auto">
                        {c.label || c.id}
                    </Text>
                    <Commands lines={[c.command]} />
                    {c.flagged ? (
                        <Text role="caption" tone="warning" dir="auto">
                            {c.flagged}
                        </Text>
                    ) : null}
                </Stack>
            ))}
        </Stack>
    );
}

function ReviewDetails({ skill }: { skill: SkillLinkEntry }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    const safety = skill.safety;
    if (!safety) return null;
    const noticed = [
        ...safety.concerns.map((c) => ({ text: c.why, where: `${c.file}:${c.line}` })),
        ...safety.scripted_notes.map((n) => ({ text: n.message, where: `${n.file}:${n.line}` })),
    ];
    return (
        <Disclosure title={t('settings.skills.link.details')} open={open} onToggle={() => setOpen((v) => !v)} headerTestID="skill-review-details">
            <Stack gap="md">
                <CommandGroup title={t('skill.review.reads')} commands={safety.commands.filter((c) => c.kind === 'read')} />
                <CommandGroup title={t('skill.review.changes')} commands={safety.commands.filter((c) => c.kind !== 'read')} />
                {safety.unsorted.length > 0 ? (
                    <Stack gap="xs">
                        <Text role="label" weight="semibold">
                            {t('skill.review.unsorted')}
                        </Text>
                        <Commands lines={safety.unsorted} />
                    </Stack>
                ) : null}
                {noticed.length > 0 ? (
                    <Stack gap="xs">
                        <Text role="label" weight="semibold">
                            {t('skill.review.noticed')}
                        </Text>
                        {noticed.map((n, i) => (
                            <Text key={i} role="label" tone="secondary" dir="auto">
                                {`${n.text} ${isolate(n.where, 'ltr')}`}
                            </Text>
                        ))}
                    </Stack>
                ) : null}
                {safety.model ? (
                    <Text role="caption" tone="muted">
                        {t(safety.hosted ? 'skill.review.readByHosted' : 'skill.review.readBy', { model: safety.model })}
                    </Text>
                ) : null}
            </Stack>
        </Disclosure>
    );
}

function version(s: SkillLinkEntry): string {
    return s.update && s.installed_version && s.installed_version !== s.version ? `${s.installed_version} → ${s.version}` : s.version;
}

/** The one decision about a picked skill: what it is, whether it passed, and Add. */
export function SkillReview({ file, onAdded, onCancel }: { file: SkillFile; onAdded(result: SkillLinkAddResponse): void; onCancel(): void }) {
    const t = useT();
    const skills = useSkillsClient();
    const [preview, setPreview] = useState<SkillLinkPreviewResponse | null>(null);
    const [picked, setPicked] = useState<string[]>([]);
    const { busy, error, setError, run } = useWork();
    // The file is read once; a language change must not upload it again.
    const now = useRef({ skills, t });
    useEffect(() => {
        now.current = { skills, t };
    });

    useEffect(() => {
        const upload = new AbortController();
        now.current
            .skills()
            .preview(file, upload.signal)
            .then((p) => {
                if (upload.signal.aborted) return;
                setPreview(p);
                setPicked(firstPicks(p.skills));
            })
            .catch((err: unknown) => {
                if (!upload.signal.aborted) setError(describeError(err, now.current.t));
            });
        return () => upload.abort();
    }, [file, setError]);

    const running = preview?.skills.filter(checking).map((s) => s.check_id!).join(' ') ?? '';
    useEffect(() => {
        if (!running) return undefined;
        const poll = new AbortController();
        const timer = setInterval(() => {
            for (const id of running.split(' ')) {
                now.current
                    .skills()
                    .getCheck(id, poll.signal)
                    .then((state) => {
                        if (poll.signal.aborted || !state.done) return;
                        setPreview((p) => p && { ...p, skills: p.skills.map((s) => (s.check_id === id ? { ...s, safety: state.safety } : s)) });
                    })
                    .catch((err: unknown) => {
                        if (!poll.signal.aborted) setError(describeError(err, now.current.t));
                    });
            }
        }, CHECK_POLL_MS);
        return () => {
            clearInterval(timer);
            poll.abort();
        };
    }, [running, setError]);

    if (!preview) {
        return (
            <Stack gap="md">
                {error ? <Notice tone="danger" message={error} testID="skill-review-error" /> : (
                    <Row gap="sm">
                        <Spinner size="sm" />
                        <Text role="label" tone="secondary">
                            {t('skill.review.reading', { name: file.name })}
                        </Text>
                    </Row>
                )}
                <Button label={t(error ? 'skill.close' : 'settings.skills.link.cancel')} variant="secondary" full onPress={onCancel} testID="skill-review-cancel" />
            </Stack>
        );
    }

    const one = preview.skills.length === 1 ? preview.skills[0]! : null;
    const offered = preview.skills.filter(addable);
    const chosen = offered.filter((s) => picked.includes(s.name));
    const add = () =>
        run(async () => {
            const result = await skills().add(file, preview.pin, chosen.map((s) => s.name), chosen.filter(elsewhere).map((s) => s.name));
            if (result.added.length > 0) onAdded(result);
            else setError(Object.entries(result.failed).map(([name, why]) => `${name}: ${why}`).join(' '));
        });

    return (
        <Stack gap="lg">
            {preview.skills.map((s) => (
                <Card key={s.path || s.name}>
                    <Stack gap="sm">
                        {one || !addable(s) ? (
                            <Text role="title" weight="semibold" dir="auto" accessibilityRole="header">
                                {s.name}
                            </Text>
                        ) : (
                            <ChoiceList
                                multiple
                                options={[{ value: s.name, label: s.name }]}
                                value={picked.filter((n) => n === s.name)}
                                onChange={(on) => setPicked((prev) => [...prev.filter((n) => n !== s.name), ...on])}
                                testID={`skill-pick-${s.name}`}
                            />
                        )}
                        {s.version ? (
                            <Text role="caption" tone="muted" dir="ltr">
                                {version(s)}
                            </Text>
                        ) : null}
                        {s.description ? <Text dir="auto">{s.description}</Text> : null}
                        {s.error ? (
                            <Notice tone="danger" message={s.error} />
                        ) : (
                            <>
                                <Text testID="skill-review-sentence">{reviewSentence(s, t)}</Text>
                                {s.has_code ? (
                                    <Text role="label" tone="secondary">
                                        {t('skill.review.runsPrograms')}
                                    </Text>
                                ) : null}
                                {s.untested?.length ? <Notice tone="warning" role="note" message={t('skill.review.untested')} /> : null}
                                {elsewhere(s) ? <Notice tone="warning" role="note" message={t('skill.review.elsewhere', { from: s.installed_from || s.name })} /> : null}
                                <SafetyLine skill={s} />
                            </>
                        )}
                        <ReviewDetails skill={s} />
                    </Stack>
                </Card>
            ))}
            {error ? <Notice tone="danger" message={error} testID="skill-review-error" /> : null}
            {offered.length > 0 ? (
                <Text role="caption" tone="muted">
                    {t('settings.skills.link.trust')}
                </Text>
            ) : null}
            <Stack gap="sm">
                {offered.length > 0 ? (
                    <Button
                        label={t(busy ? 'settings.skills.link.adding' : addLabel(preview.skills, chosen))}
                        full
                        wrap
                        busy={busy}
                        disabled={chosen.length === 0}
                        onPress={() => void add()}
                        testID="skill-review-add"
                    />
                ) : null}
                <Button
                    label={t(one && elsewhere(one) ? 'skill.review.keepOld' : offered.length > 0 ? 'settings.skills.link.cancel' : 'skill.close')}
                    variant="secondary"
                    full
                    wrap
                    disabled={busy}
                    onPress={onCancel}
                    testID="skill-review-cancel"
                />
            </Stack>
        </Stack>
    );
}
