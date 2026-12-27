// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertCircle, ChevronRight, Cpu, FolderOpen, HardDrive, Layers, Tag } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { useT } from '../../i18n/useT';
import * as api from '../../services/api';
import type { PreflightReport, SetupPlan } from '../../types';
import { deviceText, facts, installed, JOB_KEYS, specText } from './detected';
import { formatMemorySize, formatSize } from './format';
import { onDiskKey } from './ModelChecklist';
import { CopyButton } from './CopyButton';
import { SupportTag } from '../SupportTag';

export { specText };

/** A technical value: names, versions and paths read the same in every language. */
const Tech = ({ children }: { children: ReactNode }) => <bdi dir="ltr">{children}</bdi>;

function Row({ label, icon, children }: { label: ReactNode; icon?: ReactNode; children: ReactNode }) {
    return (
        <div className="found-row">
            {icon}
            <dt>{label}</dt>
            <dd>{children}</dd>
        </div>
    );
}

/**
 * What setup found, so the user can check it read this PC right before anything
 * downloads: the few facts that decide the setup up front, where things are
 * kept, and the rest one click away.
 */
export function DetectedSummary({ plan, hardware, onChangeMemory }: { plan: SetupPlan; hardware: PreflightReport | null; onChangeMemory?: () => void }) {
    const t = useT();
    const f = facts(plan, hardware);
    const [open, setOpen] = useState(false);
    const [openError, setOpenError] = useState<string | null>(null);
    // The folder itself, in the PC's file browser; the full path is in the link's tooltip and the copy.
    const openFolder = async (path: string) => {
        setOpenError(null);
        try {
            await api.openFileOrFolder(path, false);
        } catch (err) {
            setOpenError(t('setup.found.openFailed', { error: err instanceof Error ? err.message : String(err) }));
        }
    };
    // A value GAIA couldn't read leaves its row out, rather than a filler.
    const memoryKnown = plan.capacity_gb != null || !!f.totalMemory;
    const runtimeTitle = f.runtimes.length > 0;
    // Before a model server runs, the NPU can't be asked about yet, so that warning would be noise.
    const warnings = [...(hardware?.blockers ?? []), ...(hardware?.warnings ?? []).filter((w) => hardware?.lemonade_running || !/\bNPU\b/.test(w))];


    return (
        <section className="setup-card found" aria-label={t('setup.found.title')}>
            <div className="found-head">
                <h3 className="mc-job-title">{t('setup.found.title')}</h3>
                <CopyButton text={() => specText(plan, hardware)} label={t('setup.found.copy')} />
            </div>

            <dl className="found-glance">
                {(f.runsOn || f.npu) && (
                    <Row label={t('setup.found.runsOn')} icon={<Cpu size={20} className="duo" data-hue="teal" aria-hidden="true" />}>
                        {f.runsOn && <Tech>{f.runsOn}</Tech>}
                        {f.npu && <span className="found-chip"><Tech>NPU</Tech></span>}
                    </Row>
                )}
                {(memoryKnown || onChangeMemory) && (
                    <Row label={t('setup.found.memory')} icon={<Layers size={20} className="duo" data-hue="violet" aria-hidden="true" />}>
                        {plan.capacity_gb != null && f.totalMemory
                            ? t('setup.found.memoryOf', { size: formatMemorySize(plan.capacity_gb), total: f.totalMemory })
                            : plan.capacity_gb != null ? <Tech>{formatMemorySize(plan.capacity_gb)}</Tech>
                                : f.totalMemory ? <Tech>{f.totalMemory}</Tech> : null}
                        {onChangeMemory && <button type="button" className="link-btn found-link" onClick={onChangeMemory}>{t('setup.found.changeMemory')}</button>}
                    </Row>
                )}
                {f.freeGb != null && (
                    <Row label={t('setup.found.space')} icon={<HardDrive size={20} className="duo" data-hue="coral" aria-hidden="true" />}>
                        <Tech>{formatSize(f.freeGb)}</Tech>
                    </Row>
                )}
                {f.gaia && (
                    <Row label={t('setup.found.software')} icon={<Tag size={20} className="duo" data-hue="moss" aria-hidden="true" />}>
                        <Tech>GAIA {f.gaia}</Tech>
                        {f.build && f.build !== 'release' && <span className="found-chip">{t(`setup.found.build.${f.build}`)}</span>}
                    </Row>
                )}
            </dl>

            <div className="found-paths">
                {([['setup.found.modelsFolder', f.modelsPath], ['setup.found.gaiaFolder', f.gaiaHome]] as const).map(([key, path]) => (
                    path && (
                        <button key={key} type="button" className="link-btn found-open" onClick={() => void openFolder(path)} title={path}>
                            <FolderOpen size={13} aria-hidden="true" /> {t(key)}
                        </button>
                    )
                ))}
                {openError && <p className="setup-error" role="alert">{openError}</p>}
            </div>

            {/* The backend's own words, in English, wait behind a translated heading. */}
            {warnings.length > 0 && (
                <details className="dl-details found-warnings">
                    <summary><AlertCircle size={13} aria-hidden="true" /> {t('setup.found.noticed')}</summary>
                    <ul>
                        {warnings.map((w) => <li key={w}><Tech>{w}</Tech></li>)}
                    </ul>
                </details>
            )}

            <button type="button" className="setup-log-toggle found-more" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
                <ChevronRight size={13} className={open ? 'is-open' : ''} aria-hidden="true" /> {t('setup.found.details')}
            </button>
            {open && (
                <div className="found-details">
                    <h4 className="found-group">{t('setup.found.software')}</h4>
                    <dl className="found-list">
                        {f.gaia && (
                            <Row label={<Tech>GAIA</Tech>}>
                                <Tech>{f.gaia}</Tech>
                                {f.build && f.build !== 'release' && <span className="found-chip">{t(`setup.found.build.${f.build}`)}</span>}
                            </Row>
                        )}
                        <Row label={t('setup.found.agent')}>
                            {f.sys?.agent_version ? <Tech>{f.sys.agent_version}</Tech> : <span className="found-muted">{t('setup.found.agentLater')}</span>}
                        </Row>
                        <Row label={t('setup.found.server')}>
                            {plan.lemonade.mode === 'external' ? t('setup.found.serverYours') : t('setup.found.serverOwn')}
                            {f.sys?.lemonade_version && <> <Tech>{f.sys.lemonade_version}</Tech></>}
                            {plan.lemonade.url && <span className="found-sub"><Tech>{plan.lemonade.url}</Tech></span>}
                        </Row>
                    </dl>

                    {runtimeTitle && <h4 className="found-group">{t('setup.found.runtime')}</h4>}
                    {f.runtimes.length ? (
                        <div className="found-table-wrap"><table className="found-table">
                            <thead className="visually-hidden">
                                <tr>
                                    <th scope="col">{t('setup.found.col.runtime')}</th>
                                    <th scope="col">{t('setup.found.col.device')}</th>
                                    <th scope="col">{t('setup.found.col.version')}</th>
                                    <th scope="col">{t('setup.found.col.state')}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {f.runtimes.map(({ name, b }) => (
                                    <tr key={b.recipe}>
                                        <th scope="row"><Tech>{name}</Tech></th>
                                        <td><Tech>{b.backend}</Tech></td>
                                        <td><Tech>{b.version ?? ''}</Tech></td>
                                        <td className={installed(b) ? 'is-installed' : undefined}>
                                            {t(installed(b) ? 'setup.pc.backend.installed' : 'setup.pc.backend.available')}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table></div>
                    ) : null}

                    {(plan.catalog ?? []).length > 0 && <h4 className="found-group">{t('setup.found.models')}</h4>}
                    {(plan.catalog ?? []).length ? (
                        <div className="found-table-wrap"><table className="found-table">
                            <thead className="visually-hidden">
                                <tr>
                                    <th scope="col">{t('setup.found.col.model')}</th>
                                    <th scope="col">{t('setup.found.col.job')}</th>
                                    <th scope="col">{t('setup.found.col.tested')}</th>
                                    <th scope="col">{t('setup.found.col.size')}</th>
                                    <th scope="col">{t('setup.found.col.state')}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {(plan.catalog ?? []).map((e) => (
                                    <tr key={e.id}>
                                        <th scope="row" title={e.id}><bdi>{e.name}</bdi></th>
                                        <td>{e.roles.map((r) => t(JOB_KEYS[r])).join(' · ')}</td>
                                        {/* The same label Customize gives it; an optional extra has none. */}
                                        <td>
                                            <SupportTag support={e.support} experimental={!!e.experimental} />
                                        </td>
                                        <td><Tech>{e.full_size_gb ?? e.size_gb ? formatSize((e.full_size_gb ?? e.size_gb) as number) : ''}</Tech></td>
                                        <td className={e.downloaded ? 'is-installed' : undefined}>
                                            {t(e.downloaded ? onDiskKey(plan.lemonade?.remote) : 'setup.found.notDownloaded')}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table></div>
                    ) : null}

                    <h4 className="found-group">{t('setup.found.hardware')}</h4>
                    <dl className="found-list">
                        {(f.sys?.os ?? hardware?.os) && <Row label={t('setup.found.os')}><Tech>{f.sys?.os ?? hardware?.os}</Tech></Row>}
                        {(f.cpu || f.sys?.processor) && (
                            <Row label={t('setup.found.cpu')}>
                                <Tech>{f.cpu?.name ?? f.sys?.processor}</Tech>
                                {f.cpu?.cores ? <span className="found-sub">{t('setup.found.cores', { cores: String(f.cpu.cores), threads: String(f.cpu.threads ?? f.cpu.cores) })}</span> : null}
                            </Row>
                        )}
                        <Row label={t('setup.found.gpu')}>
                            {f.graphics ? <Tech>{f.graphics}</Tech> : <span className="found-muted">{t('setup.found.none')}</span>}
                        </Row>
                        <Row label={t('setup.found.npu')}>
                            {f.npus.length ? <Tech>{f.npus.map(deviceText).join('; ')}</Tech> : <span className="found-muted">{t('setup.found.none')}</span>}
                        </Row>
                    </dl>
                </div>
            )}
        </section>
    );
}
