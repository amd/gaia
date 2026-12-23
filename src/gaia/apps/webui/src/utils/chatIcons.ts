// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * How each chat icon is drawn. The names and their hues mirror `_GROUPS` in
 * src/gaia/ui/chat_icons.py; tests/unit/chat/ui/test_chat_icons.py holds the two together.
 */

import {
    Banknote, BriefcaseBusiness, Bug, Calculator, Calendar, Camera, Car, ChartPie, Clapperboard, CloudSun, CookingPot,
    Dumbbell, FileText, FlaskConical, Gamepad2, Gift, Globe, GraduationCap, HeartPulse, House, Languages, Laptop,
    Lightbulb, Mail, MessageCircle, MessagesSquare, Music, Newspaper, Palette, PawPrint, PenLine, Phone, Plane,
    Presentation, Scale, Search, Settings, Shield, ShoppingBag, Sprout, SquareCheckBig, SquareTerminal, Table2,
    UsersRound, Wrench,
    type LucideIcon,
} from 'lucide-react';

/** `--hue-*` in styles/index.css, and the quiet text colour. */
export const CHAT_HUES = ['sky', 'violet', 'teal', 'moss', 'coral', 'rose', 'neutral'] as const;
export type ChatHue = (typeof CHAT_HUES)[number];

export const CHAT_ICONS = {
    document: { hue: 'sky', icon: FileText },
    spreadsheet: { hue: 'sky', icon: Table2 },
    presentation: { hue: 'sky', icon: Presentation },
    chart: { hue: 'sky', icon: ChartPie },
    calendar: { hue: 'sky', icon: Calendar },
    tasks: { hue: 'sky', icon: SquareCheckBig },
    work: { hue: 'sky', icon: BriefcaseBusiness },
    legal: { hue: 'sky', icon: Scale },
    code: { hue: 'violet', icon: SquareTerminal },
    bug: { hue: 'violet', icon: Bug },
    computer: { hue: 'violet', icon: Laptop },
    web: { hue: 'violet', icon: Globe },
    security: { hue: 'violet', icon: Shield },
    science: { hue: 'violet', icon: FlaskConical },
    study: { hue: 'violet', icon: GraduationCap },
    math: { hue: 'violet', icon: Calculator },
    idea: { hue: 'violet', icon: Lightbulb },
    mail: { hue: 'teal', icon: Mail },
    message: { hue: 'teal', icon: MessagesSquare },
    call: { hue: 'teal', icon: Phone },
    translate: { hue: 'teal', icon: Languages },
    news: { hue: 'teal', icon: Newspaper },
    travel: { hue: 'moss', icon: Plane },
    car: { hue: 'moss', icon: Car },
    weather: { hue: 'moss', icon: CloudSun },
    nature: { hue: 'moss', icon: Sprout },
    pet: { hue: 'moss', icon: PawPrint },
    sport: { hue: 'moss', icon: Dumbbell },
    money: { hue: 'coral', icon: Banknote },
    shopping: { hue: 'coral', icon: ShoppingBag },
    food: { hue: 'coral', icon: CookingPot },
    home: { hue: 'coral', icon: House },
    repair: { hue: 'coral', icon: Wrench },
    health: { hue: 'rose', icon: HeartPulse },
    family: { hue: 'rose', icon: UsersRound },
    party: { hue: 'rose', icon: Gift },
    music: { hue: 'rose', icon: Music },
    photo: { hue: 'rose', icon: Camera },
    video: { hue: 'rose', icon: Clapperboard },
    art: { hue: 'rose', icon: Palette },
    game: { hue: 'rose', icon: Gamepad2 },
    writing: { hue: 'rose', icon: PenLine },
    chat: { hue: 'neutral', icon: MessageCircle },
    search: { hue: 'neutral', icon: Search },
    settings: { hue: 'neutral', icon: Settings },
} as const satisfies Record<string, { hue: ChatHue; icon: LucideIcon }>;

export type ChatIconName = keyof typeof CHAT_ICONS;
export const CHAT_ICON_NAMES = Object.keys(CHAT_ICONS) as ChatIconName[];

/** The icon every chat starts with, and one no topic fits. */
export const NEUTRAL_ICON: ChatIconName = 'chat';

/** A name this build can't draw (sent by a newer server) shows as the neutral icon. */
export function chatIconName(name: string | undefined): ChatIconName {
    return (CHAT_ICON_NAMES as string[]).includes(name ?? '') ? (name as ChatIconName) : NEUTRAL_ICON;
}

export function chatHue(hue: string | undefined, icon: ChatIconName): ChatHue {
    return (CHAT_HUES as readonly string[]).includes(hue ?? '') ? (hue as ChatHue) : CHAT_ICONS[icon].hue;
}
