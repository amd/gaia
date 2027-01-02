// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { StarterPrint } from '../components/StarterPrint';
import { engineeringPrint } from './workModel';

/** Inks come from the same print set as the starter examples. */
function subject(name: string) {
    switch (name) {
        case 'vector': return <>
            <path fill="var(--print-ivory)" d="M0 0h266v92H0z"/>
            <path fill="var(--print-honey)" d="M35 92Q76 4 124 44T233 0v92Z"/>
            <path d="M37 72C90 72 86 24 134 24S175 67 219 67" fill="none" stroke="currentColor" strokeWidth="5"/>
            <path d="M86 24h95" stroke="currentColor" strokeWidth="2"/>
            <circle cx="86" cy="24" r="5"/><circle cx="181" cy="24" r="5"/>
            <path d="M126 16h16v16h-16Z" fill="var(--print-ivory)" stroke="currentColor" strokeWidth="4"/>
        </>;
        case 'planner': return <>
                <path opacity=".13" d="M0 92V46L117 0h112L72 92Zm116 0L266 11v81Z"/>
                <path d="M29 92 98 17l105 55 24 20Z" opacity=".25"/>
                <g transform="rotate(-7 120 47)">
                    <rect x="74" y="17" width="97" height="62" rx="5" fill="var(--print-ivory)"/>
                    <path d="M74 32V17h97v15Z"/>
                    <path stroke="currentColor" strokeWidth="5" strokeLinecap="round" d="M88 11v11m24-11v11m23-11v11m21-11v11"/>
                    <path opacity=".54" stroke="currentColor" strokeWidth="6" strokeDasharray="9 6" d="M84 44h73M84 56h73M84 68h42"/>
                    <circle r="7" cx="118" cy="56" fill="none" className="ink-stroke" pathLength="1"
                        strokeWidth="3" stroke="var(--print-honey)"/>
                </g>
                <circle cx="173" cy="59" r="26"/>
                <circle cx="173" cy="59" r="21" fill="var(--print-sun)"/>
                <path d="M173 43v16l12 5" stroke="currentColor" strokeWidth="3" fill="none" strokeLinecap="round"/>
                <path d="M201 34l9-10m-4 18 12-3" fill="none" stroke="currentColor" strokeWidth="2"/>
            </>;
        case 'shop': return <>
                <circle cx="47" cy="31" r="19" fill="var(--print-sun)"/>
                <path opacity=".16" d="M0 39h58v43h11V7h38v75h77V28h26v18h56v46H0Z"/>
                <path opacity=".35" d="M0 78h266v14H0Z"/>
                <path d="M77 27h111v53H77Z"/>
                <path d="M84 41h57v30H84Zm65 0h30v39h-30Z" fill="var(--print-ivory)"/>
                <path d="M93 70v-9h19v9m6 0V54h15v16m19-4v-3h6v3Z"/>
                <path d="M97 61V49h13v12m9-7h13v3h-13Z" fill="var(--print-honey)"/>
                <path d="m70 32 10-19h104l10 19q0 13-15.5 5-7 8-15.5 0-7 8-15.5 0-7 8-15.5 0-7 8-15.5 0-7 8-15.5 0-7 8-15.5 0Q70 45 70 32"/>
                <path fill="var(--print-ivory)" d="m70 32 10-19h13l-7.5 19c0 13-15.5 13-15.5 0m31 0 5-19h13l-2.5 19c0 13-15.5 13-15.5 0m31 0V13h13l2.5 19c0 13-15.5 13-15.5 0m31 0-5-19h13l7.5 19c0 13-15.5 13-15.5 0"/>
                <path className="ink-lift" d="m155 53 19-2 1 10-19 2Z" fill="var(--print-honey)"/>
                <path d="M58 64h23v16H58Zm-9 16h142v4H45Z"/>
                <path d="M67 64h5v9h-5Z" fill="var(--print-honey)"/>
                <path d="M197 61q-17-25 4-18 12-13 13 4 20 18-7 17v17h-4V62Z"/>
            </>;
        case 'celebration': return <>
                <path opacity=".14" d="M0 0h68l65 88-120-38H0Zm175 92 62-92h29v72Z"/>
                <path d="M0 0q135 53 266 0" fill="none" stroke="currentColor" strokeWidth="2"/>
                <path d="m30 10 18 5-13 13zm55 13 17 2-10 15zm56 3 17-1-7 16zm57-5 17-3-5 16z"/>
                <path d="m58 19 17 3-11 14zm55 7h17l-9 15zm56-1 17-2-6 16z" fill="var(--print-honey)"/>
                <path d="M0 80q118-7 266-1v13H0Z" opacity=".4"/>
                <path d="M105 81V62q0-9 10-9h48q9 0 9 9v19ZM90 81h96v5H90Z"/>
                <path d="M139 55V40" stroke="currentColor" strokeWidth="4"/>
                <path d="M91 81h95v4H91zm14-19q0-9 10-9h48q9 0 9 9-6 10-13 0-7 10-13 0-6 10-13 0-7 10-13 0-8 10-15 0Z" fill="var(--print-ivory)"/>
                <path fill="var(--print-honey)" d="M105 72h67v4h-67Z"/>
                <path className="ink-lift" fill="var(--print-sun)" d="M139 29c-17 13 10 19 0 0"/>
                <path d="m78 63 7 5m104-15 9-8M83 49l8 8m109 9 9 3" fill="none" stroke="currentColor" strokeWidth="3"/>
            </>;
        case 'climb': return <>
                <circle fill="var(--print-sun)" cx="64" cy="32" r="21"/>
                <path opacity=".17" d="M0 44 34 33l36 18 51-14 67 17 78-19v57H0Z"/>
                <path opacity=".33" d="M0 60 38 48l30 22 48-13 46 4 59-20 45 8v43H0Z"/>
                <path d="M266 0h-74l-11 11-33-2-8 7 9 16-7 8 5 12-16 4-9 20-28 6-8 10h180Z"/>
                <path fill="var(--sky)" opacity=".35" d="m177 14 17-4 10 10-22 20-9 26-27 15 14-25-1-15 16-5zm46 0 19 13-28 41-7-20z"/>
                <path d="M134 92c-19-30 9-35 4-51q-3-10 3-23" className="ink-stroke" pathLength="1"
                    stroke="var(--print-honey)" strokeWidth="2.5" fill="none"/>
                <path d="m129 53-15 4-8 13m21-17 12-1 6 7m-18-6-6-15 5-11m-4 13 9-7 9-2"
                    stroke="currentColor" strokeLinecap="round" strokeWidth="4" fill="none"/>
                <path d="m118 38 7-3 7 15-8 4Z" fill="var(--print-honey)"/>
                <circle cx="116" cy="32" r="5"/><path d="M110 32q-2-9 8-6l5 6z" fill="var(--print-ivory)"/>
                <path d="M0 70q29 8 94 22H0zM57 92l9-35 12 35zM44 92l7-23 9 23z"/>
            </>;
        case 'collection': return <>
                <path opacity=".12" d="M0 0h123L21 92H0zm266 7L162 92h104Z"/>
                <g transform="rotate(-5 131 53)">
                    <path d="M65 19h53l8 8h70v52H65Z"/>
                    <path d="M74 26h99v47H74Z" fill="var(--print-honey)"/>
                    <path d="M101 16h84v56h-84z" fill="var(--print-ivory)"/>
                    <path d="M112 25h37v4h-37zm0 10h57v2h-57zm0 8h48v2h-48Z"/>
                    <path d="M65 79 53 40h63l8 8h62l10 31Z" fill="var(--print-ivory)" stroke="currentColor" strokeWidth="2"/>
                    <path d="M79 60h34v6H79Z"/>
                    <path className="ink-lift" d="M168 46V27q0-14 12-14t12 14v32q0 10-8 10t-8-10V29"
                        fill="none" stroke="var(--print-honey)" strokeWidth="4" strokeLinecap="round"/>
                </g>
                <path d="M202 24l7-8m-4 19 12-2" stroke="currentColor" strokeWidth="2"/>
            </>;
        case 'ledger': return <>
                <path fill="currentColor" opacity=".16" d="M0 67h266v25H0z"/>
                <g transform="rotate(7 140 45)">
                    <rect x="115" y="11" width="88" height="70" rx="3" fill="currentColor"/>
                    <path d="M119 14h76v62h-76z" fill="var(--print-ivory)"/>
                    <path d="M134 22h23v5h-23zm1 11h50v2h-50zm0 11h50v2h-50zm0 11h50v2h-50zm26 8h24v3h-24Z"/>
                    <path stroke="currentColor" strokeWidth="3" strokeDasharray="3 6" d="M124 20v51"/>
                </g>
                <path d="M75 39v33c0 9 39 9 39 0V39Z"/>
                <path d="M75 50q18 13 39 0m-39 11q18 13 39 0" stroke="var(--print-ivory)" strokeWidth="2" fill="none"/>
                <ellipse cx="94.5" cy="39" rx="19.5" ry="7" fill="var(--print-honey)" className="ink-lift"/>
                <path d="m133 66 44-44 4 4-44 44-8 3Z" fill="var(--print-honey)" className="ink-slide"/>
            </>;
        case 'product': return <>
                <path fill="currentColor" opacity=".15" d="M0 37 110 0v92H0zm246 55H124L266 3v70z"/>
                <g transform="rotate(-10 123 50)">
                <path d="M66 17h109v68H66z" fill="currentColor"/>
                <path d="M73 23h93v55H73z" fill="var(--print-ivory)"/>
                <path d="M80 32h32v5H80zm0 12h73v2H80zm0 8h73v2H80zm0 8h57v2H80z" fill="currentColor"/>
                </g>
                <g transform="rotate(7 161 48)">
                <path d="M104 13h93v68h-93z" fill="var(--print-ivory)" stroke="currentColor" strokeWidth="2"/>
                <path d="M115 27h68M115 44h68M115 61h68" stroke="currentColor" opacity=".48"/>
                <path d="M119 23h22v9h-22zM133 40h32v9h-32z" fill="currentColor"/>
                <path className="ink-slide" d="M156 57h29v9h-29z" fill="var(--print-honey)"/>
                </g>
                <circle cx="201" cy="20" r="7" fill="var(--print-honey)"/>
                <path d="M209 10l8-6m-2 14 9-2" stroke="currentColor" strokeWidth="2"/>
            </>;
        case 'deck': return <>
                <path opacity=".14" d="M0 92V47l38-11 33 28 94-30 43 22 58-22v58z"/>
                <path d="M139 55 112 92m27-37 24 37" fill="none" stroke="currentColor" strokeWidth="6"/>
                <path d="M82 12h113v59H82z" fill="var(--print-ivory)"/>
                <path d="M77 9h123v6H77zm0 59h123v6H77zM96 27h23v4H96zm0 10h15v3H96z"/>
                <path className="ink-grow" d="M126 60V43h12v17zm17 0V31h12v29z"/>
                <path className="ink-grow" d="M160 60V21h12v39z" fill="var(--print-honey)"/>
                <circle cx="211" cy="23" r="10" fill="var(--print-sun)"/>
                <path d="M0 85q53-9 114 0t152-3v10H0" opacity=".36"/>
            </>;
        case 'patch': return <>
                <path className="ink-setting" d="M0 92V60L157 0h55L81 92Zm150 0 116-73v73Z" opacity=".16"/>
                <g transform="rotate(7 164 44)">
                    <rect x="121" y="9" width="74" height="69" rx="3"/>
                    <path fill="var(--print-ivory)" d="M125 18h66v55h-66z"/>
                    <path d="M135 26h27v3h-27zm9 9h36v3h-36zm0 12h28v3h-28zm-9 13h34v3h-34z"/>
                    <path d="M132 36h7m-7 12h7m-3.5-3.5v7" stroke="var(--print-honey)" strokeWidth="2.5"/>
                </g>
                <path stroke="currentColor" fill="none" strokeWidth="5" strokeLinecap="round" d="M81 76V17m0 45c0-20 29-10 29-29V21"/>
                <path className="ink-stroke" pathLength="1" d="M81 62c0-20 29-10 29-29V21" stroke="var(--print-honey)" strokeWidth="4" fill="none"/>
                <g stroke="currentColor" strokeWidth="4" fill="var(--print-ivory)">
                    <circle cx="81" cy="72" r="7"/><circle cx="81" cy="18" r="7"/>
                    <circle cx="110" cy="21" r="7" fill="var(--print-sun)"/>
                </g>
            </>;
        case 'bench': return <>
                <path className="ink-setting" opacity=".15" d="M0 0h81l40 92H33Zm171 0h95v31L110 92Z"/>
                <path className="ink-setting" d="M0 73h266v19H0Z" opacity=".21"/>
                <path d="M84 73v8h15v-8m63 0v8h15v-8"/>
                <rect x="67" y="15" width="126" height="61" rx="7"/>
                <rect x="74" y="22" width="78" height="47" rx="6" fill="var(--print-ivory)"/>
                <path d="M93 22v47m20-47v47m20-47v47M74 38h78M74 53h78" opacity=".21" stroke="currentColor"/>
                <path d="M78 53h12V36h11v17h12V36h11v17h12V36h12" className="ink-stroke" pathLength="1" stroke="currentColor" strokeWidth="3" fill="none"/>
                <circle cx="171" cy="38" r="11" fill="var(--print-sun)"/>
                <path stroke="currentColor" strokeWidth="3" d="m171 38 6-7"/>
                <circle cx="168" cy="60" r="5" fill="var(--print-honey)"/>
                <path d="M168 60q4 32 37 25c21-5 14-28 5-37" fill="none" stroke="var(--print-honey)" strokeWidth="3"/>
                <path d="m208 53-6-16 6-3 6 16Z"/>
                <path d="m205 36-4-9" stroke="currentColor" strokeWidth="2"/>
            </>;
        case 'release': return <>
                <path className="ink-setting" d="M0 77 123 0h61L79 92H0Zm124 15 142-67v67Z" opacity=".15"/>
                <path className="ink-setting" d="M44 85h179l-33-16H79Z" opacity=".23"/>
                <path fill="var(--print-ivory)" d="M98 6h70v37H98Z"/>
                <path d="M106 14h31v4h-31Zm0 8h51v2h-51Zm0 6h40v2h-40Z"/>
                <rect x="78" y="33" width="110" height="11" rx="4"/>
                <path className="ink-slide" d="M74 30h23v4H77v11h-5V30Z"/>
                <path d="M91 41h84l17 31v10H74V72Z"/>
                <path fill="var(--print-sun)" d="M91 41h84l-8 10H99Z"/>
                <path d="M132 43v-9" stroke="var(--print-honey)" strokeWidth="6"/>
                <path stroke="var(--print-ivory)" strokeWidth="5" strokeDasharray="5 4" d="M95 58h77m-81 8h86"/>
                <path d="M110 73h46v4h-46Z" fill="var(--print-honey)"/>
                <path d="M201 61h16l-2 17h-12Zm15 3q14 2 0 10" fill="none" stroke="currentColor" strokeWidth="3"/>
            </>;
        case 'website': return <>
                <path className="ink-setting" opacity=".17" d="M0 14 120 92H0Zm84 78L220 0h46v46l-69 46Z"/>
                <rect x="64" y="9" width="127" height="75" rx="5"/>
                <path fill="var(--print-ivory)" d="M69 21h117v58H69Z"/>
                <path stroke="var(--print-sun)" strokeWidth="3" strokeDasharray="3 3" d="M71 15h17"/>
                <path d="M79 33h38v5H79zm0 10h31v2H79zm0 6h23v2H79zm48-19h49v32h-49Z" opacity=".67"/>
                <path d="M127 62v-6l15-15 7 7 9-5 18 12v7Z"/>
                <circle cx="162" cy="38" r="5" fill="var(--print-sun)"/>
                <path d="M79 57h22v6H79ZM79 70h97v3H79Z" fill="var(--print-honey)"/>
                <path className="ink-slide" d="m168 52 32 12-14 4 10 13-7 5-9-13-10 11Z" stroke="var(--print-ivory)" strokeWidth="2"/>
            </>;
        case 'code': return <>
                <path className="ink-setting" d="M0 87 53 18l48 74H0m166 0 77-66 23 15v51" opacity=".17"/>
                <path className="ink-setting" d="m44 85 169-8 26 15H28z" opacity=".35"/>
                <rect x="78" y="11" width="115" height="67" rx="5"/>
                <path fill="var(--print-ivory)" d="M86 19h99v50H86zM74 78h122l12 5H61z"/>
                <path d="m122 34-11 9 11 9m26-18 11 9-11 9" fill="none" stroke="currentColor" strokeWidth="4"/>
                <path pathLength="1" className="ink-stroke" stroke="var(--print-honey)" d="m140 28-9 31" strokeWidth="4"/>
                <path d="M54 56h13l-1 18H55z"/>
                <circle cx="55" cy="37" r="9" fill="var(--print-sun)"/>
            </>;
        case 'statement': return <>
                <path opacity=".13" d="M0 70h266v22H0z"/>
                <ellipse cx="133" cy="81" rx="79" ry="4" opacity=".17"/>
                <path d="M74 39 128 7q5-3 10 0l54 32v41H74z"/>
                <g className="ink-lift">
                    <path d="M90 16h86v54H90z" fill="var(--print-ivory)"/>
                    <path d="M99 23h24v5H99zm0 11h42v2H99zm0 8h32v2H99zm48-8h19v2h-19zm0 8h19v2h-19z"/>
                    <rect x="141" y="49" width="25" height="6" fill="var(--print-honey)"/>
                </g>
                <path d="M74 39l59 29 59-29v41H74z" fill="var(--print-honey)"/>
                <path d="m74 80 52-26q7-3 14 0l52 26Z" fill="var(--print-sun)"/>
                <path d="M65 33 53 27m12 18H48m153-10 12-7m-12 18h16" fill="none" stroke="currentColor" strokeWidth="2"/>
            </>;
        case 'invoice': return <>
                <path opacity=".17" d="M0 61h266v31H0z"/>
                <path d="M30 81h205" stroke="currentColor" opacity=".26" strokeWidth="4"/>
                <g transform="rotate(-10 96 42)">
                <path d="M80 10h63v73l-7-5-7 5-7-5-7 5-7-5-7 5-7-5-7 5-7-5z" fill="var(--print-ivory)"/>
                <path d="M89 21h25v5H89zm0 13h44v2H89zm0 10h44v2H89zm0 11h44v2H89zm24 9h20v4h-20z"/>
                </g>
                <g transform="rotate(9 172 49)">
                <rect x="144" y="16" width="44" height="63" rx="6"/>
                <path d="M151 24h30v11h-30z" fill="var(--print-sun)"/>
                <path d="M152 45h30m-30 10h30m-30 10h30" stroke="var(--print-ivory)" strokeWidth="5" strokeDasharray="6 5"/>
                </g>
                <circle className="ink-lift" cx="203" cy="65" r="12" fill="var(--print-honey)"/>
            </>;
        case 'family': return <>
                <circle className="ink-lift" cx="200" cy="25" r="15" fill="var(--print-sun)"/>
                <path opacity=".2" d="M0 69q42-44 95-17t84 5q43-29 87-9v44H0"/>
                <path d="M0 78q60-14 137-7t129-2v23H0" opacity=".6"/>
                <path d="M92 45h78v32H92z" fill="var(--print-ivory)"/>
                <path d="M77 48 131 9l54 39zm28 7h11v12h-11zm39 0h11v12h-11zM124 55h13v23h-13z"/>
                <circle cx="131" cy="33" r="8" fill="var(--print-ivory)"/>
                <path stroke="currentColor" d="M131 28v5l4 2M65 50v30m132-20v20" strokeWidth="2" fill="none"/>
                <circle cx="65" cy="47" r="17"/>
                <circle cx="197" cy="57" r="14"/>
                <path fill="var(--print-honey)" d="M123 77h15l44 15h-65z"/>
            </>;
        case 'ski': return <>
                <circle cx="198" cy="25" r="18" fill="var(--print-sun)"/>
                <path opacity=".4" d="m0 76 55-52 45 26 63-19 59 21 44-24v64H0"/>
                <path d="m0 88 63-30 35-36 9 6 21-22 34 39 18-6 64 53H0"/>
                <path fill="var(--print-ivory)" d="m76 45 22-23 9 6 21-22 34 39-19-12-3 10-10-15-19 35 10-40-14 17-9-11z"/>
                <path fill="var(--print-ivory)" d="M0 70q50 13 118 3t148-9v28H0z"/>
                <path d="M0 75q21-2 55 17H0zm192 17q41-17 74-18v18z"/>
                <path pathLength="1" className="ink-stroke" fill="none" d="M145 91q33-8 3-13t12-12" stroke="var(--print-honey)" strokeWidth="2"/>
                <path d="m211 74 9-26 9 26zm18 7 12-39 12 39zM21 80l10-35 10 35z"/>
            </>;
        case 'travel': return <>
                <circle cx="183" cy="21" r="15" fill="var(--print-sun)"/>
                <path opacity=".18" d="M0 50q37-19 78 2t100-7q48-17 88-6v53H0Z"/>
                <path d="M0 80q43-8 123-5t143-2v19H0" opacity=".5"/>
                <path d="M94 38h70a6 6 0 0 1 6 6v32H88V44a6 6 0 0 1 6-6m16 0V26h35v12h-5v-7h-25v7"/>
                <path d="M100 38h7v38h-7zm49 0h7v38h-7z" fill="var(--print-ivory)"/>
                <g transform="rotate(15 157 52)">
                <path fill="var(--print-honey)" d="M142 48h27v16h-27z"/>
                <circle cx="147" cy="56" r="2"/>
                </g>
                <path className="ink-slide" d="M63 30l13-4-6-9 3-1 14 7 12-2 2 2-15 5-8 14h-4l4-13-12 4Z"/>
            </>;
        case 'conversation': return <>
                <path opacity=".16" d="M0 0h70L0 68ZM166 92l100-76v76z"/>
                <g transform="rotate(-7 130 46)">
                <path d="M79 19h75v45h-52l-15 11V64h-8Z" fill="var(--print-ivory)"/>
                <path d="M92 32h42v4H92zm0 9h29v4H92z"/>
                </g>
                <g transform="rotate(7 165 51)">
                <path d="M128 31h62v36h-8v12l-14-12h-40z"/>
                <path className="ink-slide" d="M141 49h36" stroke="var(--print-sun)" strokeWidth="6" strokeDasharray="6 7"/>
                </g>
                <circle cx="200" cy="21" r="8" fill="var(--print-honey)"/>
            </>;
        default: return null;
    }
}

/** Two visits, in the user's calendar. The buttons on the back give full dates. */
function calendarLeaf(day: string, front: boolean) {
    return (
        <g transform={front ? 'translate(137 46) rotate(5)' : 'translate(85 45) rotate(-13)'}>
            <path d="M-28-27H29V29L24 33H-28Z" opacity=".17"/>
            <path d="M-28-28H28V21L18 31H-28Z" fill="var(--print-ivory)"/>
            <path d="M-28-28H28V-16H-28Z" fill={front ? 'currentColor' : 'var(--print-honey)'}/>
            <path d="M-17-32v9M17-32v9" stroke="currentColor" strokeLinecap="round" strokeWidth="4"/>
            <path d="M18 31V21H28Z" fill="var(--print-honey)"/>
            <text x={front ? 0 : -2} y="16" direction="ltr" textAnchor="middle" fontSize="31"
                fontFamily="Georgia, serif" fontWeight="bold">{day}</text>
        </g>
    );
}

function WeekPrint({ days }: { days: string[] }) {
    return (
        <svg aria-hidden="true" data-print="week" viewBox="0 0 266 92" preserveAspectRatio="xMidYMid slice" fill="currentColor">
            <path className="ink-setting" d="M0 0h79L0 70ZM97 92l106-92h63v26l-77 66Z" opacity=".12"/>
            <circle cx="189" cy="44" r="25" fill="var(--print-sun)"/>
            <path opacity=".24" d="M48 77l49-44 75 21-28 24-51 10Z"/>
            <g className="day-dates">
                <g className="day-page">{calendarLeaf(days[1], false)}</g>
                {calendarLeaf(days[0], true)}
                <path d="M120 69q19-4 33-1" className="ink-stroke" pathLength="1" fill="none"
                    stroke="var(--print-honey)" strokeWidth="2.4" strokeLinecap="round"/>
            </g>
            <g className="ink-setting" transform="translate(178 75) rotate(-51)">
                <path d="M-8 0 4-5h42V5H4Z" fill="var(--print-honey)"/>
                <path d="M-8 0 4-5V5Z" fill="var(--print-ivory)"/>
                <path d="m-8 0 6-2v4Zm48-5h6V5h-6Z"/>
            </g>
        </svg>
    );
}

export function WorkPrint({ name, title, days }: { name: string; title?: string; days?: string[] }) {
    if (days?.length === 2) return <WeekPrint days={days} />;
    const print = name === 'code' && title ? engineeringPrint(title) ?? name : name;
    const drawing = subject(print);
    if (!drawing) return <StarterPrint topic={name} />;
    return (
        <svg aria-hidden="true" data-print={print} viewBox="0 0 266 92" preserveAspectRatio="xMidYMid slice" fill="currentColor">
            {drawing}
        </svg>
    );
}
