// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Small screen prints for known starters. No prompt parsing or image requests. */
function subject(topic: string) {
    switch (topic) {
        case 'privacy':
            return <>
                <path d="M113 43V30a20 20 0 0 1 40 0v13" fill="none" stroke="currentColor" strokeWidth="8" />
                <rect x="96" y="38" width="74" height="46" rx="7" />
                <path d="M128 62a8 8 0 1 1 10 0l2 11h-14Z" fill="var(--print-sun)" />
                <path d="M102 44h60" stroke="var(--print-ivory)" strokeWidth="3" opacity=".45" />
            </>;
        case 'research-report':
            return <>
                <path d="M12 83 75 32l42 46M46 57l29-25 19 19-20-8-6 10-3-8Z" fill="var(--print-ivory)" />
                <path d="M0 81 52 53 75 32 61 65l30-17 43 36Z" opacity=".6" />
                <path d="m122 83 19-34 20 34m-20-32v33" stroke="currentColor" strokeWidth="4" fill="none" />
                <g transform="rotate(-24 143 43)">
                    <path d="M98 40h22v7H98zM112 37h28v12h-28zM130 33h48v20h-48zM174 30h7v26h-7z" />
                    <path d="M138 33h5v20h-5zM164 33h5v20h-5z" fill="var(--print-honey)" />
                    <path d="M132 35h40v4h-40z" fill="var(--print-ivory)" opacity=".35" />
                </g>
            </>;
        case 'cards.try.recipe':
            return <>
                <path d="M88 47h85q-6 36-43 36T88 47" />
                <path d="M91 54h79M97 64h67" stroke="var(--print-honey)" strokeWidth="4" />
                <path d="m142 46 23-30" stroke="currentColor" strokeWidth="6" strokeLinecap="round" />
                <path d="M90 47q4-13 18-9 12-22 26 0 11-1 12 9" fill="var(--print-ivory)" />
                <ellipse cx="183" cy="66" rx="10" ry="13" fill="var(--print-ivory)" transform="rotate(21 183 66)" />
                <path d="M72 76q-11-23-3-48m-3 23-13-8m14-1 10-10m-9 31-14-6m15 1 13-9" fill="none" stroke="currentColor" strokeWidth="3" />
            </>;
        case 'coding':
        case 'troubleshooting':
        case 'website':
            return <>
                <rect x="84" y="14" width="99" height="61" rx="5" />
                <path d="M91 21h85v48H91z" fill="var(--print-ivory)" />
                <path d="m119 35-12 10 12 10m26-20 12 10-12 10m-7-25-10 30" stroke="currentColor" strokeWidth="4" fill="none" />
                <path d="M70 74h128l-8 7H80Z" />
            </>;
        case 'inbox-triage':
            return <g transform="rotate(-7 135 50)">
                <path d="M92 28h86v52H92z" /><path d="m93 30 42 31 42-31M93 77l28-23m56 23-28-23" stroke="var(--print-ivory)" strokeWidth="3" />
                <path d="M54 43h31M46 53h36M60 63h23" stroke="currentColor" strokeWidth="3" />
            </g>;
        case 'check-in':
        case 'automation':
            return <>
                <circle cx="133" cy="49" r="35" /><circle cx="133" cy="49" r="29" fill="var(--print-ivory)" />
                <path d="M133 27v22l17 9M112 17l-9 9m50-9 9 9" stroke="currentColor" fill="none" strokeWidth="5" />
            </>;
        case 'document-brief':
        case 'summarize':
        case 'review':
        case 'cards.try.checklist':
        case 'cards.try.bill':
        case 'data-analysis':
        case 'files':
            return <g transform="rotate(-8 132 48)">
                <path d="M93 23h69v58H93z" opacity=".55" />
                <path d="M102 13h62v69h-62z" fill="var(--print-ivory)" />
                <path d="M110 23h36v5h-36zM110 35h44v2h-44zM110 44h41v2h-41zM110 53h38v2h-38zM110 62h42v2h-42z" />
                {topic === 'summarize' ? <>
                    <path d="M110 43h39m-39 10h23" stroke="var(--print-honey)" strokeWidth="7" opacity=".7" />
                    <path d="m146 67 29-43 7 5-29 43-11 7Z" />
                </> : topic === 'cards.try.bill' || topic === 'data-analysis' ? <>
                    <circle cx="167" cy="61" r="21" fill="var(--print-honey)" />
                    <path d="M155 68v-8h5v8zm9 0V54h5v14zm9 0V47h5v21z" />
                </> : topic === 'cards.try.checklist' || topic === 'review' ? <>
                    <circle cx="161" cy="59" r="20" />
                    <path d="m150 58 8 8 14-16" stroke="var(--print-ivory)" strokeWidth="4" fill="none" />
                </> : <>
                    <circle cx="159" cy="49" r="17" fill="var(--print-ivory)" fillOpacity=".7" stroke="currentColor" strokeWidth="4" />
                    <path d="m170 61 15 20" stroke="currentColor" strokeWidth="6" />
                </>}
            </g>;
        default: return null;
    }
}

function Setting({ topic }: { topic: string }) {
    if (topic === 'research-report' || topic === 'check-in') {
        return <>
            <circle cx="207" cy="30" r="17" fill="var(--print-sun)" />
            <path d="M0 51 32 39 70 53 113 25 173 60 236 40 266 52V92H0Z" opacity=".17" />
            <path d="M0 67Q33 43 87 63T181 57T266 61V92H0Z" opacity=".32" />
            <path d="M23 25q10-8 16 0 6-6 13 0M196 51h26" stroke="currentColor" fill="none" opacity=".65" />
            <path d="M0 76Q50 70 99 77T188 75T266 74V92H0Z" opacity=".88" />
        </>;
    }
    if (topic === 'cards.try.recipe' || topic === 'cards.try.bill') {
        return <>
            <path d="M0 66h266v26H0Z" opacity=".17" />
            <path d="M0 77h266M0 89h266M7 78h252" stroke="currentColor" strokeWidth="6" opacity=".15" />
            <path d="M0 79h266" stroke="currentColor" strokeDasharray="9 9" strokeWidth="25" opacity=".22" />
            <path d="M205 62V28h37v34Z" fill="var(--print-ivory)" />
            <path d="M203 26h41v6h-41zM206 45h35v16h-35z" opacity=".55" />
            <ellipse cx="142" cy="78" rx="62" ry="5" opacity=".24" />
        </>;
    }
    return <>
        <path d="M0 0h90L0 77Zm266 92h-90l90-77Z" opacity=".13" />
        <g transform="rotate(16 203 47)">
            <path d="M172 23h58v72h-58z" fill="var(--print-ivory)" opacity=".58" />
            <path d="M183 34h30m-30 10h38m-38 8h38m-38 8h32" stroke="currentColor" strokeWidth="3" opacity=".38" />
        </g>
        <path d="m34 79 44-60 6 5-44 60-10 7Z" fill="var(--print-honey)" />
        <path d="m78 19 6 5-5 7-6-5ZM30 91l4-12 6 5Z" />
    </>;
}

export function StarterPrint({ topic }: { topic: string }) {
    const image = subject(topic);
    if (!image) return null;
    return (
        <svg aria-hidden="true" viewBox="0 0 266 92" preserveAspectRatio="xMidYMid slice" fill="currentColor">
            <Setting topic={topic} />
            <g transform="translate(13 5) scale(.9)">{image}</g>
        </svg>
    );
}
