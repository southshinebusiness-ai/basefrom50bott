"""
Раздел ULTIMATE GUIDE.
Оплата проверяется через YooMoney webhook (автоматически).
"""
from contextlib import suppress
from datetime import datetime, timedelta
from aiogram import Router, F, Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, FSInputFile, LinkPreviewOptions, Message
from aiogram.fsm.context import FSMContext
from pathlib import Path
from html import escape

from db import database as db
from utils.keyboards import guide_menu, payment_buttons
from utils.helpers import generate_payment_label, generate_yoomoney_link
from content import texts, marketing_texts
from config import config

router = Router()


def priced_text(text: str) -> str:
    """Цена в описании должна совпадать с суммой реального платежа."""
    price = f"{config.PRICE_ULTIMATE_GUIDE:,}".replace(",", " ")
    return text.replace("1 990 ₽", f"{price} ₽")


def offer_notice() -> str:
    """Ненавязчивая ссылка на опубликованную оферту перед покупкой."""
    return (
        "Оплачивая доступ, ты принимаешь условия "
        f'<a href="{escape(config.OFFER_URL, quote=True)}">публичной оферты</a>.'
    )


def checkout_text() -> str:
    return texts.GUIDE_BUY.format(
        price=f"{config.PRICE_ULTIMATE_GUIDE:,}".replace(",", " "),
        offer_notice=offer_notice(),
        access_notice=texts.GUIDE_AUTO_ACCESS,
        privacy_url=escape(config.PRIVACY_URL, quote=True),
    )


async def create_secure_invite(bot: Bot, user_id: int) -> str | None:
    """Создаёт invite-ссылку с запросом на вступление."""
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=config.PRIVATE_CHANNEL_ID,
            creates_join_request=True,
            expire_date=datetime.now() + timedelta(days=3),
            name=f"User {user_id}"
        )
        return invite.invite_link
    except Exception as e:
        await db.log_event(user_id, "invite_link_error", {"error": str(e)})
        return None


async def send_guide_screen(bot: Bot, chat_id: int, user_id: int, state: FSMContext):
    """Показывает экран ULTIMATE GUIDE без привязки к CallbackQuery."""
    await db.log_event(user_id, "view_guide")

    # Удаляем баннер любого раздела
    try:
        data = await state.get_data()
        for key in ("banner_msg_id", "calc_banner_id"):
            bid = data.get(key)
            if bid:
                try:
                    await bot.delete_message(chat_id, bid)
                except Exception:
                    pass
        await state.update_data(banner_msg_id=None, calc_banner_id=None)
    except Exception:
        pass

    banner = Path("content/images/banner_guide_ultimate_20261025.jpg")
    if banner.exists():
        try:
            msg = await bot.send_photo(chat_id, FSInputFile(banner))
            await state.update_data(banner_msg_id=msg.message_id)
        except Exception:
            pass

    await bot.send_message(
        chat_id,
        priced_text(marketing_texts.GUIDE_DESCRIPTION) + "\n\n" + offer_notice(),
        reply_markup=guide_menu(),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "guide")
async def show_guide(callback: CallbackQuery, bot: Bot, state: FSMContext):
    chat_id = callback.message.chat.id

    try:
        await callback.message.delete()
    except Exception:
        pass

    await send_guide_screen(
        bot=bot,
        chat_id=chat_id,
        user_id=callback.from_user.id,
        state=state,
    )
    await callback.answer()


@router.callback_query(F.data == "guide_buy")
async def initiate_payment(callback: CallbackQuery, bot: Bot):
    """Создаёт платёж и показывает кнопку оплаты."""
    user_id = callback.from_user.id

    user = await db.get_user(user_id)
    if user and user.get("purchased_guide"):
        invite_link = await create_secure_invite(bot, user_id)
        await callback.answer()
        if invite_link:
            await callback.message.answer(
                "✅ <b>У тебя уже есть оплаченный доступ.</b>\n\n"
                f"Вот новая ссылка для вступления:\n👉 {invite_link}",
                parse_mode="HTML", disable_web_page_preview=True
            )
        else:
            await callback.message.answer(
                "Доступ уже оплачен, но создать ссылку не получилось. "
                "Напиши @basefrom50man."
            )
        return

    if not (config.PAYMENTS_READY and config.YOOMONEY_WALLET and config.YOOMONEY_SECRET
            and config.PRIVATE_CHANNEL_ID and config.PRICE_ULTIMATE_GUIDE > 0):
        await callback.answer()
        await callback.message.answer("⚠️ Оплата временно недоступна. Напиши @basefrom50man.")
        return

    label = generate_payment_label(user_id)
    await db.create_payment(
        user_id=user_id,
        amount=config.PRICE_ULTIMATE_GUIDE,
        product="ultimate_guide",
        label=label
    )
    await db.log_event(user_id, "payment_initiated", {
        "label": label, "amount": config.PRICE_ULTIMATE_GUIDE
    })
    await db.set_setting(f"last_label_{user_id}", label)

    pay_url = generate_yoomoney_link(
        amount=config.PRICE_ULTIMATE_GUIDE,
        label=label,
        wallet=config.YOOMONEY_WALLET
    )

    await callback.message.edit_text(
        checkout_text(),
        reply_markup=payment_buttons(pay_url),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "check_payment")
async def retire_legacy_payment_button(callback: CallbackQuery):
    """Убираем устаревшие кнопки в ранее отправленных сообщениях без повторного счёта."""
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    # Telegram may reject edits on old or already updated messages.
    with suppress(TelegramBadRequest):
        await callback.message.edit_text(
            texts.GUIDE_AUTO_ACCESS,
            reply_markup=payment_buttons(None),
        )
