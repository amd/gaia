// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { SetupPlan } from '../../../types';
import { JobModels } from '../JobModels';
import { initialSelection, pendingDownloads, savedImage, type Selection } from '../selection';
import { EMBED, GEMMA, GEMMA_CHAT, GPT_OSS, KOKORO, QWEN, QWEN_READS, SDXL, WHISPER, entry, optional, plan } from './fixtures';

let current: Selection;

function Harness({ plan: p }: { plan: SetupPlan }) {
    const [sel, setSel] = useState<Selection>(initialSelection(p));
    current = sel;
    return <JobModels plan={p} selection={sel} onSelection={setSel} onRecheck={vi.fn()} />;
}

const REAL = () => plan([QWEN_READS, GEMMA_CHAT, EMBED, GPT_OSS, WHISPER, KOKORO, SDXL]);
const job = (name: string) => within(screen.getByRole('region', { name }));
const chat = (name: RegExp) => job('Chat').getByRole('radio', { name });
const vision = (name: RegExp) => job('Reading images').getByRole('radio', { name });
const get = () => within(screen.getByRole('region', { name: "What you'll get" }));
const fact = (term: string) => get().getByText(term).closest('div') as HTMLElement;
const pending = (p: SetupPlan) => pendingDownloads(p.catalog!, current).map((e) => e.id);

describe('models by job: the document model row', () => {
    const docs = () => screen.getByRole('checkbox', { name: /Search your documents|embeddinggemma/i }).closest('li') as HTMLElement;

    it('says On this PC once the model is downloaded', () => {
        render(<Harness plan={plan([QWEN_READS, { ...EMBED, downloaded: true, size_gb: 0 }])} />);
        expect(docs()).toHaveTextContent('On this PC');
        expect(docs()).not.toHaveTextContent('checked during setup');
    });

    it('says its file is on this PC when nothing is left to download, not "0.0 GB"', () => {
        render(<Harness plan={plan([QWEN_READS, { ...EMBED, downloaded: false, size_gb: 0, partial: false }])} />);
        expect(docs()).toHaveTextContent('On this PC, checked during setup');
        expect(docs()).not.toHaveTextContent('0.0 GB');
    });
});

describe('models by job: support labels', () => {
    it('shows one recommendation per job and keeps Verified only on the other rows', () => {
        render(<Harness plan={REAL()} />);
        const recommended = chat(/Qwen3\.6-35B-A3B/).closest('li')!;
        const other = chat(/Gemma-4-E4B-it/);
        expect(job('Chat').getByText('Recommended for this PC').closest('li')).toBe(recommended);
        expect(recommended).not.toHaveTextContent('Verified');
        expect(screen.queryByText(/Verified models are tested/)).toBeNull();
        expect(job('Documents and memory').getByText('Recommended for this PC').closest('li')).not.toHaveTextContent('Verified');

        fireEvent.click(other);
        expect(other).toBeChecked();
        expect(other.closest('li')).toHaveClass('is-ticked');
        expect(other.closest('li')).toHaveTextContent('Verified');
        expect(recommended).not.toHaveClass('is-ticked');
        expect(job('Chat').getByText('Recommended for this PC').closest('li')).toBe(recommended);
    });

    it('keeps untested models behind a closed disclosure, under a warning, and warns again once one is picked', () => {
        const mine = entry({ id: 'my-model', name: 'My own model', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested' });
        render(<Harness plan={plan([QWEN_READS, GEMMA_CHAT, EMBED, mine])} />);
        const more = screen.getByText('Show untested models (1)').closest('details')!;
        expect(more).not.toHaveAttribute('open');
        fireEvent.click(screen.getByText('Show untested models (1)'));
        expect(more).toHaveAttribute('open');
        expect(chat(/My own model/).closest('li')).toHaveTextContent('Untested');
        expect(chat(/My own model/).closest('li')).not.toHaveTextContent('Verified');
        expect(screen.getByText(/Untested models are used at your own risk/)).toBeInTheDocument();
        expect(screen.queryByText(/we haven't tested it/)).not.toBeInTheDocument();
        fireEvent.click(chat(/My own model/));
        const warning = screen.getByRole('note');
        expect(warning).toHaveTextContent("GAIA will use this model, but we haven't tested it.");
        expect(warning).toAppearBefore(screen.getByRole('switch', { name: 'Experimental backends' }));
    });

    it('tags an untested model on an untested backend once, as Untested backend', () => {
        const loom = entry({ id: 'Qwen3-8B-Loom', name: 'Qwen3 8B Loom', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', backend_untested: true, recipe: 'loom' });
        render(<Harness plan={plan([QWEN_READS, GEMMA_CHAT, EMBED, loom])} />);
        fireEvent.click(screen.getByText('Show untested models (1)'));
        const row = chat(/Qwen3 8B Loom/).closest('li')!;
        expect(within(row).getByText('Untested backend')).toHaveClass('is-untested-backend');
        expect(within(row).queryByText('Untested')).not.toBeInTheDocument();
        expect(chat(/Qwen3\.6-35B-A3B/).closest('li')).not.toHaveTextContent('Untested backend');
    });

    it('tags Qwen4 on Loom Experimental in place of Verified, with a crash warning, and never recommends it', () => {
        const loom = entry({ id: 'Qwen4-35B-A3B-Loom', name: 'Qwen4 35B A3B on Loom', recipe: 'loom', experimental: true });
        render(<Harness plan={plan([QWEN_READS, GEMMA_CHAT, EMBED, loom])} />);
        const row = chat(/Qwen4 35B A3B on Loom/).closest('li')!;
        expect(within(row).getByText('Experimental')).toHaveClass('is-experimental');
        expect(row).not.toHaveTextContent('Verified');
        expect(row).not.toHaveTextContent('Recommended for this PC');
        expect(within(row).getByRole('note')).toHaveTextContent('Experimental: may crash. If chat stops, switch to Qwen4 35B A3B.');
        const pick = chat(/Qwen3\.6-35B-A3B/).closest('li')!;
        expect(pick).toHaveTextContent('Recommended for this PC');
        expect(pick).not.toHaveTextContent('Experimental');
    });

    it('opens the untested models when the chat model already is one', () => {
        const mine = entry({ id: 'my-model', name: 'My own model', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', planned: true });
        render(<Harness plan={plan([mine, GEMMA_CHAT, EMBED])} />);
        expect(screen.getByText('Show untested models (1)').closest('details')).toHaveAttribute('open');
        expect(chat(/My own model/)).toBeChecked();
    });

    it('lists no chat model setup does not offer on this PC, but keeps the one already chosen', () => {
        const tooBig = entry({ id: 'gpt-oss-120b-mxfp4-GGUF', name: 'gpt-oss 120B', support: 'untested', fits: false, fit_code: 'memory', need_gb: 75.1, capacity_gb: 55.7 });
        const flash = entry({ id: 'user.Qwen3.8-Flash-Next-GGUF', name: 'Qwen3.8 Flash Next', support: 'untested', setup_offer: false });
        const kept = { ...GPT_OSS, fits: false as const, fit_code: 'memory' as const, setup_offer: true, planned: true };
        render(<Harness plan={plan([kept, QWEN_READS, GEMMA_CHAT, EMBED, tooBig, flash])} />);
        expect(job('Chat').queryByRole('radio', { name: /gpt-oss 120B/ })).not.toBeInTheDocument();
        expect(job('Chat').queryByRole('radio', { name: /Flash Next/ })).not.toBeInTheDocument();
        expect(screen.queryByText(/Show untested models/)).not.toBeInTheDocument();
        expect(chat(/gpt-oss 20B/)).toBeChecked();
    });

    it('shows no support label on an optional extra', () => {
        render(<Harness plan={REAL()} />);
        expect(screen.getByRole('checkbox', { name: /Speech to text/ }).closest('li')).not.toHaveTextContent(/Verified|Untested/);
    });

    it("warns with real numbers when a chat model won't fit", () => {
        const big = { ...QWEN_READS, fits: false as const, need_gb: 27.1, capacity_gb: 16 };
        render(<Harness plan={plan([big, GEMMA_CHAT, EMBED])} />);
        expect(chat(/Qwen3\.6-35B-A3B/).closest('li')).toHaveTextContent('Needs about 25.2 GB; this PC has 14.9 GB. It may be very slow or fail to load.');
    });

    it("says an NPU model can't run here, rather than calling it too big, and can't be picked", () => {
        const npu = entry({
            id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B (NPU)', recipe: 'flm', gaia_model: true,
            fits: false, need_gb: 10.2, capacity_gb: 64, fit_reason: 'needs an AMD Ryzen AI NPU and its driver', fit_code: 'npu',
        });
        // Already the chat model (an older pick), so the NPU rows show.
        render(<Harness plan={plan([{ ...npu, planned: true, selected: true }, GEMMA_CHAT, EMBED])} />);
        const row = chat(/Gemma 4 E4B \(NPU\)/).closest('li');
        expect(row).toHaveTextContent('Runs only on a Ryzen AI NPU, and this PC has none that can run it.');
        expect(row).not.toHaveTextContent(/Needs about|more memory/);
        expect(chat(/Gemma 4 E4B \(NPU\)/)).toBeDisabled();
    });
});

describe('models by job: reading images', () => {
    it("needs nothing more when the chat model reads images, so Gemma isn't downloaded", () => {
        const p = REAL();
        render(<Harness plan={p} />);
        expect(screen.getByText(`Handled by ${QWEN.name}`)).toBeInTheDocument();
        expect(screen.getByText('Nothing more to download')).toBeInTheDocument();
        expect(job('Reading images').queryByRole('radio')).not.toBeInTheDocument();
        expect(pending(p)).not.toContain(GEMMA.id);
        expect(fact('Reading images')).toHaveTextContent(QWEN.name);
    });

    it('preselects Gemma, and recommends it, when the picked chat model has no vision', () => {
        const p = REAL();
        render(<Harness plan={p} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        expect(screen.getByText("gpt-oss 20B can't read images, so we picked a model for that job.")).toBeInTheDocument();
        expect(vision(/Gemma-4-E4B-it/)).toBeChecked();
        expect(vision(/Gemma-4-E4B-it/).closest('li')).toHaveTextContent('Recommended for this PC');
        expect(vision(/Gemma-4-E4B-it/).closest('li')).not.toHaveTextContent('Verified');
        expect(pending(p)).toEqual(expect.arrayContaining([GPT_OSS.id, GEMMA.id]));
        expect(fact('Reading images')).toHaveTextContent(GEMMA.name);
    });

    it('recommends only the model GAIA would pick for reading images, and keeps the others Verified', () => {
        const onDisk = { downloaded: true, size_gb: 0 };
        render(<Harness plan={plan([{ ...QWEN_READS, ...onDisk }, { ...GEMMA_CHAT, ...onDisk }, GPT_OSS, EMBED])} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        const tagged = () => job('Reading images').getAllByText('Recommended for this PC').map((tag) => tag.closest('li'));
        expect(tagged()).toEqual([vision(/Gemma-4-E4B-it/).closest('li')]);
        expect(vision(/Qwen3\.6-35B-A3B/).closest('li')).toHaveTextContent('Verified');

        // The label is GAIA's advice, so it stays put when the user picks another.
        fireEvent.click(vision(/Qwen3\.6-35B-A3B/));
        expect(tagged()).toEqual([vision(/Gemma-4-E4B-it/).closest('li')]);
    });

    it('offers no experimental model for reading images unless experimental backends are on', () => {
        const loom = entry({ id: 'Qwen4-35B-A3B-Loom', name: 'Qwen4 35B A3B on Loom', recipe: 'loom', experimental: true, downloaded: true, size_gb: 0, reads_images: true });
        const catalog = [QWEN_READS, GEMMA_CHAT, GPT_OSS, EMBED, loom];
        const off = render(<Harness plan={plan(catalog)} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        expect(vision(/Gemma-4-E4B-it/)).toBeChecked();
        expect(job('Reading images').queryByRole('radio', { name: /on Loom/ })).not.toBeInTheDocument();
        off.unmount();

        render(<Harness plan={plan(catalog, { experimental_backends: true })} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        expect(vision(/on Loom/)).not.toBeChecked();
    });

    it("says untested, not can't read images, for a chat model Lemonade labels vision, and offers it only with untested backends on", () => {
        const loom = entry({ id: 'my-vision', name: 'My vision model', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', planned: true, vision_label: true });
        const off = render(<Harness plan={plan([loom, GEMMA_CHAT, EMBED])} />);
        expect(job('Reading images').queryByRole('radio', { name: /My vision model/ })).not.toBeInTheDocument();
        off.unmount();

        const p = plan([loom, GEMMA_CHAT, EMBED], { experimental_backends: true });
        render(<Harness plan={p} />);
        expect(screen.getByText("My vision model hasn't been tested for reading images, so we picked a tested model for that job.")).toBeInTheDocument();
        expect(screen.queryByText(/can't read images/)).not.toBeInTheDocument();
        expect(vision(/Gemma-4-E4B-it/)).toBeChecked();
        expect(vision(/My vision model/).closest('li')).toHaveTextContent('Untested');

        fireEvent.click(vision(/My vision model/));
        expect(vision(/My vision model/)).toBeChecked();
        expect(pending(p)).not.toContain(GEMMA.id);
        expect(fact('Reading images')).toHaveTextContent('My vision model');
    });

    it('offers another downloaded vision-labeled model in Reading images', () => {
        const customVl = entry({ id: 'custom-vl', name: 'Custom VL', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', vision_label: true });
        const p = plan([QWEN_READS, GEMMA_CHAT, GPT_OSS, EMBED, customVl], { experimental_backends: true });
        render(<Harness plan={p} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        expect(vision(/Gemma-4-E4B-it/)).toBeChecked();
        expect(vision(/Custom VL/).closest('li')).toHaveTextContent('Untested');

        fireEvent.click(vision(/Custom VL/));
        expect(vision(/Custom VL/)).toBeChecked();
        expect(pending(p)).not.toContain(GEMMA.id);
        expect(fact('Reading images')).toHaveTextContent('Custom VL');
    });

    it('Skip for now says what is lost, drops the download, and shows off in the summary', () => {
        const p = REAL();
        render(<Harness plan={p} />);
        fireEvent.click(chat(/gpt-oss 20B/));
        fireEvent.click(vision(/Skip for now/));
        expect(vision(/Skip for now/)).toBeChecked();
        expect(screen.getByRole('note')).toHaveTextContent('Reading images needs a model that can see. GAIA will ask before downloading one.');
        expect(pending(p)).not.toContain(GEMMA.id);
        expect(fact('Reading images')).toHaveTextContent('Off for now');
    });

    it('opens the other vision models on request and can pick one', () => {
        const p = REAL();
        render(<Harness plan={p} />);
        fireEvent.click(screen.getByRole('button', { name: 'Choose a different model for images' }));
        fireEvent.click(vision(/Gemma-4-E4B-it/));
        expect(pending(p)).toContain(GEMMA.id);
        expect(fact('Reading images')).toHaveTextContent(GEMMA.name);
        expect(screen.getByRole('button', { name: 'Hide the other models for images' })).toHaveAttribute('aria-expanded', 'true');
    });

    // Product bug: "Use the chat model" sends VISION_NONE, the same value as Skip for now.
    it('Use the chat model keeps the chat model reading images', () => {
        const p = REAL();
        render(<Harness plan={p} />);
        fireEvent.click(screen.getByRole('button', { name: 'Choose a different model for images' }));
        fireEvent.click(vision(/Gemma-4-E4B-it/));
        fireEvent.click(vision(/Use the chat model/));
        expect(fact('Reading images')).toHaveTextContent(QWEN.name);
    });

    // Product bug: the chat model is in use, yet no radio in the group is checked.
    it('shows Use the chat model as the choice while it is', () => {
        render(<Harness plan={REAL()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Choose a different model for images' }));
        const useChat = vision(/Use the chat model/);
        expect(useChat).toBeChecked();
        expect(useChat.closest('li')).toHaveClass('is-ticked');
        fireEvent.click(vision(/Gemma-4-E4B-it/));
        expect(useChat.closest('li')).not.toHaveClass('is-ticked');
    });
});

describe('models by job: documents and extras', () => {
    it('warns what stops working without the embedding model', () => {
        render(<Harness plan={REAL()} />);
        const docs = screen.getByRole('checkbox', { name: /embeddinggemma/ });
        expect(docs).toBeChecked();
        fireEvent.click(docs);
        expect(screen.getByRole('note')).toHaveTextContent('Without it, document search and memory stay off until you add it in Settings.');
        expect(fact('Documents and memory')).toHaveTextContent('Off for now');
    });

    it('leaves the extras off, and lists each one ticked in the summary', () => {
        render(<Harness plan={REAL()} />);
        const speech = screen.getByRole('checkbox', { name: /Speech to text/ });
        const voice = screen.getByRole('checkbox', { name: /Text to speech/ });
        expect(speech).not.toBeChecked();
        expect(voice).not.toBeChecked();
        expect(fact('Voice')).toHaveTextContent('Off for now');
        fireEvent.click(speech);
        fireEvent.click(voice);
        expect(fact('Voice')).toHaveTextContent('Speech to text, Text to speech');
    });

    it('shows a size for each extra', () => {
        render(<Harness plan={REAL()} />);
        expect(screen.getByRole('checkbox', { name: /Speech to text/ }).closest('li')).toHaveTextContent('1.6 GB');
    });

    it('greys out image creation under a compact chat model, says why, and unticks it', () => {
        const p = REAL();
        render(<Harness plan={p} />);
        const images = screen.getByRole('checkbox', { name: /Creating images/ });
        fireEvent.click(images);
        expect(images).toBeChecked();
        expect(fact('Creating images')).toHaveTextContent('On');
        fireEvent.click(chat(/Gemma-4-E4B-it/));
        expect(images).toBeDisabled();
        expect(images).not.toBeChecked();
        expect(images.closest('li')).toHaveTextContent("Gemma-4-E4B-it doesn't have this feature yet. Choose a larger chat model to use it.");
        expect(fact('Creating images')).toHaveTextContent('Not available with this chat model');
        expect(pending(p)).not.toContain(SDXL.id);
    });

    it('offers an image model already on the server, and downloads nothing for it', () => {
        const noise = optional({ id: 'TheNoise-Model', name: 'TheNoise Model', roles: ['image_creation'], downloaded: true, size_gb: 0, image_choice: true });
        const p = plan([QWEN_READS, GEMMA_CHAT, EMBED, SDXL, noise]);
        render(<Harness plan={p} />);
        expect(screen.queryByRole('checkbox', { name: /Creating images/ })).not.toBeInTheDocument();
        const images = job('Creating images');
        expect(images.getByText(/already has image models/)).toBeInTheDocument();
        const mine = images.getByRole('radio', { name: /TheNoise Model/ });
        expect(mine.closest('li')).not.toHaveTextContent('Untested');
        expect(images.getByRole('radio', { name: /Off for now/ })).toBeChecked();
        fireEvent.click(mine);
        expect(current.image).toBe(noise.id);
        expect(pending(p)).not.toContain(SDXL.id);
        expect(fact('Creating images')).toHaveTextContent('TheNoise Model');
        expect(savedImage(p, current)).toBe(noise.id);
        fireEvent.click(images.getByRole('radio', { name: /SDXL Turbo/ }));
        expect(current.image).toBeNull();
        expect(pending(p)).toContain(SDXL.id);
        expect(fact('Creating images')).toHaveTextContent('On');
    });

    it('says a downloaded model is on the model server, not this PC, when the server is another PC', () => {
        const noise = optional({ id: 'TheNoise-Model', name: 'TheNoise Model', roles: ['image_creation'], downloaded: true, size_gb: 0, image_choice: true });
        const local = plan([QWEN_READS, GEMMA_CHAT, EMBED, SDXL, noise].map((e) => ({ ...e, downloaded: true })));
        const { unmount } = render(<Harness plan={local} />);
        expect(job('Chat').getAllByText('On this PC').length).toBeGreaterThan(0);
        unmount();
        const remote = { ...local, lemonade: { ...local.lemonade, remote: true } };
        render(<Harness plan={remote} />);
        expect(screen.queryByText('On this PC')).not.toBeInTheDocument();
        expect(job('Chat').getAllByText('On your model server').length).toBeGreaterThan(0);
        expect(job('Creating images').getAllByText('On your model server').length).toBeGreaterThan(0);
    });

    it('starts on the image model Settings saved, and saves SDXL-Turbo when the user goes back to it', () => {
        const noise = optional({ id: 'TheNoise-Model', name: 'TheNoise Model', roles: ['image_creation'], downloaded: true, size_gb: 0, image_choice: true });
        const p = plan([QWEN_READS, GEMMA_CHAT, EMBED, SDXL, noise], { image_model: noise.id });
        render(<Harness plan={p} />);
        expect(job('Creating images').getByRole('radio', { name: /TheNoise Model/ })).toBeChecked();
        expect(savedImage(p, current)).toBeNull();
        fireEvent.click(job('Creating images').getByRole('radio', { name: /SDXL Turbo/ }));
        expect(savedImage(p, current)).toBe(SDXL.id);
    });

    it('greys out the server image models under a compact chat model', () => {
        const noise = optional({ id: 'TheNoise-Model', name: 'TheNoise Model', roles: ['image_creation'], downloaded: true, size_gb: 0, image_choice: true });
        render(<Harness plan={plan([QWEN_READS, GEMMA_CHAT, EMBED, SDXL, noise])} />);
        fireEvent.click(chat(/Gemma-4-E4B-it/));
        expect(job('Creating images').getByRole('radio', { name: /TheNoise Model/ })).toBeDisabled();
        expect(fact('Creating images')).toHaveTextContent('Not available with this chat model');
    });

    it('offers image creation again once a full chat model is picked', () => {
        render(<Harness plan={REAL()} />);
        fireEvent.click(chat(/Gemma-4-E4B-it/));
        fireEvent.click(chat(/Qwen3\.6-35B-A3B/));
        expect(screen.getByRole('checkbox', { name: /Creating images/ })).toBeEnabled();
    });

    // Product bug: a compact chat model with the image model on disk keeps it ticked, so the summary says On.
    it('says image creation is unavailable when a compact model starts with the image model on disk', () => {
        const compact = { ...GEMMA_CHAT, planned: true, selected: true, recommended: true };
        render(<Harness plan={plan([compact, EMBED, { ...SDXL, downloaded: true, size_gb: 0 }])} />);
        expect(fact('Creating images')).toHaveTextContent('Not available with this chat model');
    });
});

describe("models by job: what you'll get", () => {
    it('names the model for each job', () => {
        render(<Harness plan={plan([QWEN, GEMMA, EMBED])} />);
        expect(fact('Chat')).toHaveTextContent(QWEN.name);
        expect(fact('Reading images')).toHaveTextContent(GEMMA.name);
        expect(fact('Documents and memory')).toHaveTextContent(EMBED.name);
    });
});

describe('reading images on the NPU', () => {
    const NPU_GEMMA = entry({ id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B NPU', recipe: 'flm', roles: ['chat'], reads_images: true, planned: true, selected: true });
    const NPU_TEXT = entry({ id: 'qwen3-4b-FLM', name: 'Qwen3 4B NPU', recipe: 'flm', roles: ['chat'], reads_images: false, planned: true, selected: true });

    it('says an NPU model that reads images handles them, and offers no second model', () => {
        render(<Harness plan={plan([NPU_GEMMA, GEMMA_CHAT, EMBED])} />);
        expect(job('Reading images').getByText('Handled by Gemma 4 E4B NPU')).toBeInTheDocument();
        expect(job('Reading images').queryByRole('radio')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Choose a different model for images' })).not.toBeInTheDocument();
        expect(fact('Reading images')).toHaveTextContent('Gemma 4 E4B NPU');
    });

    it('says reading images is off for an NPU model that reads none', () => {
        render(<Harness plan={plan([NPU_TEXT, GEMMA_CHAT, EMBED])} />);
        expect(screen.getByText(/Qwen3 4B NPU runs on the NPU and doesn't read images/)).toBeInTheDocument();
        expect(job('Reading images').queryByRole('radio')).not.toBeInTheDocument();
        expect(fact('Reading images')).toHaveTextContent('Off on the NPU');
    });
});
