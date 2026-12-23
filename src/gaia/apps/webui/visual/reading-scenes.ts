// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** Answers that cover the range of Markdown a model writes, for checking how they read. */

import type { Page } from '@playwright/test';

import { ANSWER_SESSION, NOW } from './fixtures';

const FENCE = '```';

export const MIXED = `Nordvik is the best value. It costs **more up front**, but it is the only quote that covers installation and a ten-year warranty. I saved the comparison to \`quotes/compare.xlsx\` and the reply to \`C:\\Users\\me\\Documents\\Heat pump\\reply-to-nordvik.md\`.

## What the quotes leave out

Two of the three prices look lower than they are. Halden prices the unit alone, and its installer bills separately at an hourly rate. Fjellheim includes the work, but only from May, so you would pay for another winter of oil first.

- **Halden** leaves out installation, so its real price is about $11,400.
- **Fjellheim** can’t start before May.
  - Their March slot went to another house on your street.
  - They keep a waiting list, and one place on it is free.
- **Nordvik** can start in two weeks.

### Side by side

| Quote | Price | Warranty | Can start |
|---|---|---|---|
| Nordvik | 9800 | 10 years | In two weeks |
| Halden | 7900 | 5 years | Next month |
| Fjellheim | 10250 | 7 years | May |

> Prices hold for 30 days from the date of the offer, after which the parts are priced again.

### What to do next

1. Reply to Nordvik before Friday, while the price holds.
2. Ask them to confirm the outdoor unit’s noise level in writing.
3. Send the signed offer to the council for the grant:
   - [x] Energy report
   - [ ] Signed offer
   - [ ] Proof of address

To check the running cost yourself, use this:

${FENCE}python
def yearly_cost(kwh, cop, price):
    """Electricity cost of heating for a year."""
    return kwh / cop * price

print(yearly_cost(18_000, 3.8, 0.31))
${FENCE}

The formula and the assumptions are explained in [the energy agency’s guide](https://example.org/guides/heat-pumps/how-to-compare-quotes).`;

export const TABLES = `Visits rose in every month but August. The full counts are below.

## Visits by month

| Month | Boats | Nights | Income | Change |
|---|---|---|---|---|
| May | 142 | 310 | $6,820 | 4% |
| June | 198 | 521 | $11,462 | 9% |
| July | 264 | 803 | $17,666 | 12% |
| August | 251 | 768 | $16,896 | -3% |

## Who is responsible

| Area | Owner | What they need to decide this month |
|---|---|---|
| Pontoon | Maya | Whether the new short-stay pontoon opens before the electrics are signed off |
| Fees | Devon | The weekly discount for boats over 12 metres |
| Safety | Ines | Who replaces the lifebuoy at berth \`B-14\` |

## Every berth

| Berth | Length | Depth | Power | Water | Occupied by | Arrived | Leaves | Paid | Contact |
|---|---|---|---|---|---|---|---|---|---|
| A-01 | 12 m | 2.4 m | 16 A | Yes | Sea Holly | 3 July | 18 July | Yes | harbour@example.org |
| A-02 | 10 m | 2.1 m | 16 A | Yes | Little Tern | 5 July | 9 July | No | tern@example.org |
| B-14 | 18 m | 3.2 m | 32 A | Yes | North Wind | 1 July | 30 July | Yes | north.wind@example.org |`;

export const CODE = `The upload test fails because the client closes before the last chunk is written. Wait for \`finish()\` in \`src/upload/client.ts\`, then run the test again.

${FENCE}ts
export async function upload(file: File, client: Client): Promise<Receipt> {
    const stream = client.open(file.name);
    for await (const chunk of file.stream()) {
        await stream.write(chunk);
    }
    // Without this the socket closes with the last chunk still queued.
    await stream.finish();
    return client.receipt(stream.id, { timeoutMs: 30_000, retries: 3, checksum: await sha256(file), region: 'eu-north' });
}
${FENCE}

Run only the test that failed:

${FENCE}bash
npm test -- upload.test.ts --repeat 20
${FENCE}

The setting that changes is \`UPLOAD_FINISH_TIMEOUT_MS\`, and the log ends up in \`C:\\Users\\me\\AppData\\Local\\Kestrel\\logs\\upload-client-2026-10-16.log\`. Nothing else in \`package.json\` or \`tsconfig.json\` needs to change.`;

export const RANGE = `# Heading one
Text under heading one.
## Heading two
Text under heading two.
### Heading three
Text under heading three.
#### Heading four
Text under heading four.
##### Heading five
Text under heading five.
###### Heading six
Text under heading six.

1. First
   1. First, inside
      - Third level
        - Fourth level
2. Second

   A second paragraph in the same item.
3. Third

- [x] Done
- [ ] Still to do
  - [ ] Inside a task

A long link: https://example.org/a/very/long/path/that/keeps/going/without/any/spaces/and/then/some/more?with=a&query=string&that=never&ends=true

A long path: C:\\Users\\me\\Documents\\Harbour\\2026\\Reports and minutes\\Quarterly\\North pontoon\\inspection-notes-final-version-3.docx

Donaudampfschifffahrtselektrizitätenhauptbetriebswerkbauunterbeamtengesellschaft und Rechtsschutzversicherungsgesellschaften.

The area is \\(A = \\pi r^2\\), and the sum is

$$\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}$$

> A quote with **bold**, \`code\` and a second line.
>
> Its second paragraph.

يحتوي الملف \`compare.xlsx\` على ثلاثة عروض من Nordvik و Halden.

*Italic*, ~~struck out~~, ***both***, and \`a longer piece of inline code that has to wrap somewhere in the line\`.

---

The end.`;

export const ARABIC = `عرض **Nordvik** هو الأفضل قيمة. حفظت المقارنة في \`quotes/compare.xlsx\`.

## ما الذي تتركه العروض

السعران الآخران يبدوان أقل مما هما عليه، لأن Halden لا يشمل التركيب.

- الضمان عشر سنوات.
- يبدأ العمل خلال أسبوعين.

| العرض | السعر | الضمان |
|---|---|---|
| Nordvik | 9800 | عشر سنوات |
| Halden | 7900 | خمس سنوات |

> الأسعار سارية لمدة 30 يومًا.`;

/** The answer chat holding one question and `answer`, in place of the fixture's messages. */
export async function withAnswer(page: Page, answer: string, question = 'Compare the three heat pump quotes in C:\\Users\\me\\Documents\\Quotes and tell me which one to take. I care about the total price and about not being cold next winter.', steps: unknown[] = []): Promise<void> {
    const created_at = NOW.toISOString();
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: question, created_at, rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: answer, created_at, rag_sources: null, agent_steps: steps },
                ],
                total: 2,
            },
        }),
    );
}
