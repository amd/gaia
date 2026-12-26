# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether a control's own label names an action that cannot be undone.

Used wherever computer use presses an app's control on the user's behalf, to
put a person in front of the irreversible ones: money moved, data destroyed, something sent, shared or published,
software installed, a session ended.

Deliberately phrases, not verbs. Bare "submit", "confirm", "save", "apply",
"continue", "order" and "format" are among the most common labels there are;
gating them would put a prompt in front of every search box, sort control and
Format menu, and a gate that fires constantly is one people learn to click
through. "Order by price" must not prompt; "Place order" must.

Phrases match as whole words, so "reorder" does not trip "order" and
"Payment methods" does not trip "pay". The live-browser tools keep their own
phrase set: a web page's bare "Reset" clears a form.
"""

from __future__ import annotations

import re
from typing import FrozenSet, Tuple

#: Desktop phrases that make a label irreversible wherever they appear in it.
IRREVERSIBLE_PHRASES: Tuple[str, ...] = (
    # money
    "pay",
    "confirm payment",
    "submit payment",
    "purchase",
    "buy",
    "place order",
    "order now",
    "confirm order",
    "submit order",
    "checkout",
    "check out",
    "transfer",
    "withdraw",
    "send money",
    "donate",
    "subscribe now",
    # destruction
    "delete",
    "permanently",
    "deactivate",
    "close account",
    "remove account",
    "terminate",
    "erase",
    "wipe",
    "cancel subscription",
    "cancel order",
    "cancel membership",
    "unsubscribe",
    "uninstall",
    "format drive",
    "format disk",
    "format partition",
    "format volume",
    "quick format",
    "empty recycle bin",
    "empty trash",
    "factory reset",
    "reset this pc",
    "reset pc",
    "reset app",
    "clear all data",
    "clear browsing data",
    "clear history",
    "overwrite",
    "replace all",
    "replace the file",
    "replace the files",
    "discard",
    "don't save",
    "do not save",
    "end task",
    "end process",
    # software, trust and access
    "install",
    "run anyway",
    "approve",
    "authorize",
    "authorise",
    "grant",
    "merge",
    # publishing / outbound
    "send email",
    "send message",
    "send reply",
    "send now",
    "send invite",
    "send invitation",
    "publish",
    # ending the session
    "sign out",
    "log out",
    "log off",
    "sign off",
    "restart now",
    "restart pc",
    "restart the pc",
    "restart your pc",
    "restart computer",
    "restart device",
    "shut down",
    "shutdown",
    "power off",
    # German
    "löschen",
    "endgültig",
    "bezahlen",
    "kaufen",
    "deinstallieren",
    "abmelden",
    "veröffentlichen",
    # French
    "supprimer",
    "définitivement",
    "payer",
    "acheter",
    "désinstaller",
    "se déconnecter",
    "déconnexion",
    "publier",
    "effacer",
    # Spanish
    "eliminar",
    "borrar",
    "pagar",
    "comprar",
    "desinstalar",
    "cerrar sesión",
    "publicar",
    "permanentemente",
    # Portuguese (pagar, comprar, desinstalar, publicar as in Spanish)
    "excluir",
    "apagar",
    "sair da conta",
    "terminar sessão",
    # Italian
    "elimina",
    "cancella",
    "paga",
    "acquista",
    "compra",
    "disinstalla",
    "disconnetti",
    "pubblica",
    "definitivamente",
    # Dutch
    "verwijderen",
    "verwijder",
    "betalen",
    "kopen",
    "de-installeren",
    "afmelden",
    "uitloggen",
    "publiceren",
    "wissen",
    "definitief",
    # Arabic
    "حذف",
    "دفع",
    "شراء",
    "إلغاء التثبيت",
    "تسجيل الخروج",
    "مسح",
    "نشر",
    # Chinese (simplified)
    "删除",
    "永久",
    "付款",
    "支付",
    "购买",
    "卸载",
    "退出登录",
    "注销",
    "格式化",
    "擦除",
    "发布",
    # Japanese
    "削除",
    "支払",
    "購入",
    "アンインストール",
    "サインアウト",
    "ログアウト",
    "消去",
    "公開",
    "初期化",
)

#: Irreversible only when they are the whole label. "Send" on a mail window
#: sends; "Send optional diagnostic data" is a setting.
IRREVERSIBLE_LABELS: Tuple[str, ...] = (
    "send",
    "post",
    "reset",
    "restart",
    "remove",
    "senden",
    "absenden",
    "entfernen",
    "formatieren",
    "zurücksetzen",
    "envoyer",
    "retirer",
    "formater",
    "réinitialiser",
    "enviar",
    "quitar",
    "formatear",
    "restablecer",
    "remover",
    "formatar",
    "redefinir",
    "invia",
    "rimuovi",
    "formatta",
    "reimposta",
    "esci",
    "verzenden",
    "versturen",
    "formatteren",
    "resetten",
    "opnieuw instellen",
    "إرسال",
    "إزالة",
    "تهيئة",
    "إعادة تعيين",
    "发送",
    "移除",
    "重置",
    "送信",
    "フォーマット",
    "リセット",
    "取り除く",
)

#: Irreversible when the label starts with them: "Allow" and "Allow once" on
#: a consent prompt, but not a sentence that merely mentions sharing.
IRREVERSIBLE_LEADS: Tuple[str, ...] = ("allow", "share")

_NON_WORD = re.compile(r"[\W_]+")
#: Keyboard hints such as "Bold (Ctrl+B)" are not part of what the control does.
_SHORTCUT = re.compile(r"\([^)]*\)")


def _normalize(text: str) -> str:
    return " " + _NON_WORD.sub(" ", str(text).casefold()).strip() + " "


def _unspaced(text: str) -> bool:
    """Chinese and Japanese write words without spaces."""
    return any("぀" <= ch <= "ヿ" or "㐀" <= ch <= "鿿" for ch in text)


def _split(items: Tuple[str, ...], norm) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """(whole-word phrases, unspaced phrases), normalised."""
    spaced = tuple(norm(p) for p in items if not _unspaced(p))
    unspaced = tuple(p.replace(" ", "") for p in items if _unspaced(p))
    return spaced, unspaced


_DESKTOP_PHRASES, _DESKTOP_UNSPACED = _split(IRREVERSIBLE_PHRASES, _normalize)
_DESKTOP_LABELS: FrozenSet[str] = frozenset(
    _normalize(p).strip() for p in IRREVERSIBLE_LABELS
)
_DESKTOP_LEADS = tuple(_normalize(p).strip() for p in IRREVERSIBLE_LEADS)


def looks_irreversible(label: str) -> bool:
    """Whether a control's own label names an action that cannot be undone.

    Args:
        label: The control's accessible name.
    """
    if not label or not str(label).strip():
        return False
    text = _normalize(_SHORTCUT.sub(" ", str(label)))
    bare = text.strip()
    if bare in _DESKTOP_LABELS:
        return True
    if any(bare == lead or bare.startswith(lead + " ") for lead in _DESKTOP_LEADS):
        return True
    if any(p in text for p in _DESKTOP_PHRASES):
        return True
    # Without word spaces a substring is the best whole-phrase match there is.
    joined = bare.replace(" ", "")
    return any(p in joined for p in _DESKTOP_UNSPACED)
