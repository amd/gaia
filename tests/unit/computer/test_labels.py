# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which control labels name an action that cannot be undone."""

import pytest

from gaia.computer.labels import looks_irreversible


@pytest.mark.parametrize(
    "label",
    [
        "Pay now",
        "Pay $42.10",
        "Place order",
        "Buy",
        "Complete purchase",
        "Transfer funds",
        "Delete",
        "Delete account",
        "Permanently delete",
        "Send email",
        "Send message",
        "Send",
        "Send (Ctrl+Enter)",
        "Post",
        "Publish",
        "Uninstall",
        "Format drive",
        "Quick format",
        "Sign out",
        "Log out",
        "Restart now",
        "Restart",
        "Shut down",
        "Reset",
        "Reset this PC",
        "Empty Recycle Bin",
        "Don't save",
        "Don’t save",
        "Discard changes",
        "Replace the file in the destination",
        "End task",
        "CHECKOUT",
        "Unsubscribe",
    ],
)
def test_irreversible_labels(label):
    assert looks_irreversible(label)


@pytest.mark.parametrize(
    "label",
    [
        "",
        "   ",
        "Reorder",
        "Order by price",
        "Sort order",
        "In order to continue",
        "Payment methods",
        "Display",
        "Format",
        "Clear formatting (Ctrl+Space)",
        "Send optional diagnostic data",
        "Send to",
        "Postpone",
        "Reset zoom level to default",
        "Restart apps when I sign back in",
        "Remove from list",
        "Save",
        "Submit",
        "Confirm",
        "Apply",
        "Continue",
        "Seven",
        "Night light",
        "Paste",
        "Deleted items",
        "Sign in",
        "Bold (Ctrl+B)",
        "Buyer guide",
    ],
)
def test_ordinary_labels(label):
    assert not looks_irreversible(label)


def test_none_is_not_irreversible():
    assert not looks_irreversible(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "label",
    [
        "Allow",
        "Allow once",
        "Install",
        "Install updates",
        "Run anyway",
        "Share",
        "Share with everyone",
        "Merge pull request",
        "Approve",
        "Grant access",
        "Authorize app",
        "Overwrite",
        "Replace all",
        "Discard",
        "Remove",
    ],
)
def test_desktop_additions(label):
    assert looks_irreversible(label)


@pytest.mark.parametrize(
    "label",
    [
        "Installed apps",
        "Shared with me",
        "Allowed apps list",
        "Remove from list",
        "Granted permissions",
    ],
)
def test_desktop_additions_stay_whole_word(label):
    assert not looks_irreversible(label)


@pytest.mark.parametrize(
    "label",
    [
        # German
        "Löschen",
        "Endgültig löschen",
        "Jetzt kaufen",
        "Deinstallieren",
        "Abmelden",
        "Senden",
        "Entfernen",
        "Formatieren",
        "Zurücksetzen",
        "Veröffentlichen",
        # French
        "Supprimer",
        "Payer",
        "Acheter",
        "Désinstaller",
        "Se déconnecter",
        "Envoyer",
        "Formater",
        "Effacer",
        "Réinitialiser",
        "Publier",
        # Spanish
        "Eliminar",
        "Pagar",
        "Comprar",
        "Desinstalar",
        "Cerrar sesión",
        "Enviar",
        "Formatear",
        "Borrar",
        "Restablecer",
        "Publicar",
        # Portuguese
        "Excluir",
        "Remover",
        "Formatar",
        "Apagar",
        "Redefinir",
        "Terminar sessão",
        # Italian
        "Elimina",
        "Paga",
        "Acquista",
        "Disinstalla",
        "Invia",
        "Rimuovi",
        "Formatta",
        "Cancella",
        "Reimposta",
        "Pubblica",
        # Dutch
        "Verwijderen",
        "Betalen",
        "Kopen",
        "Afmelden",
        "Verzenden",
        "Formatteren",
        "Wissen",
        "Publiceren",
        # Arabic
        "حذف",
        "إرسال",
        "شراء",
        "إلغاء التثبيت",
        "تسجيل الخروج",
        "تهيئة",
        "مسح",
        "إعادة تعيين",
        "نشر",
        "إزالة",
        # Chinese (simplified)
        "删除",
        "永久删除",
        "发送",
        "立即购买",
        "卸载",
        "退出登录",
        "格式化",
        "擦除",
        "重置",
        "发布",
        "移除",
        # Japanese
        "削除",
        "送信",
        "購入する",
        "アンインストール",
        "サインアウト",
        "フォーマット",
        "消去",
        "リセット",
        "公開",
    ],
)
def test_other_languages(label):
    assert looks_irreversible(label)


@pytest.mark.parametrize(
    "label",
    [
        "Gelöschte Elemente",
        "Borrador",
        "Pagamento",
        "Senden Sie uns Feedback",
        "发送诊断数据",
        "送信済み",
        "Einstellungen",
        "Paramètres",
    ],
)
def test_other_languages_stay_whole_word(label):
    assert not looks_irreversible(label)
