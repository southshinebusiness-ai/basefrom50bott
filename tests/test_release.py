"""Full checkout with synthetic orders, a temporary database and fake Telegram."""
import asyncio
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from aiogram.types import Message
from aiohttp.test_utils import TestClient, TestServer

from config import config
from db import database as db
from handlers import admin, guide, join_request, main_menu, start_rf
from main import create_web_app, telegram_session
from test_webhook import signed_payload
from utils.payment_delivery import deliver_paid_access


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.enterContext(patch.multiple(
            config, DB_PATH=str(self.tmp / "test.db"), BOT_TOKEN="",
            ADMIN_ID=101, PRIVATE_CHANNEL_ID=-10042, PAYMENTS_READY=True,
            PRICE_ULTIMATE_GUIDE=1990, YOOMONEY_WALLET="test-wallet",
            YOOMONEY_SECRET="test-secret", YOOMONEY_TOKEN="",
        ))
        await db.init_db()
        self.bot = AsyncMock()
        self.bot.create_chat_invite_link.return_value.invite_link = "https://t.me/+test"
        self.user = SimpleNamespace(id=42, username="buyer", first_name="A")
        message = AsyncMock()
        message.from_user = self.user
        message.text = "/start"
        message.chat.id = 42
        self.cb = SimpleNamespace(message=message, from_user=self.user, answer=AsyncMock())
        self.state = AsyncMock()
        self.state.get_data.return_value = {}
        await main_menu.cmd_start(message, self.state, self.bot)
        self.join = SimpleNamespace(
            chat=SimpleNamespace(id=config.PRIVATE_CHANNEL_ID), from_user=self.user,
            approve=AsyncMock(), decline=AsyncMock(), bot=self.bot,
        )

    async def test_signed_payment_through_invitation_and_stats(self):
        self.bot.send_message.assert_awaited_once()
        await guide.initiate_payment(self.cb, self.bot)
        edit = self.cb.message.edit_text.await_args
        for expected in ("1 990 ₽", "Бессрочный доступ", "Разовая оплата",
                         "https://telegra.ph/Publichnaya-oferta--BAZA-OT-FIFTI-12-15",
                         "https://telegra.ph/Politika-konfidencialnosti--BAZA-OT-FIFTI-12-15"):
            self.assertIn(expected, edit.args[0])
        self.assertTrue(edit.kwargs["link_preview_options"].is_disabled)
        rows = edit.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([len(row) for row in rows], [1, 1, 1])
        self.assertEqual([row[0].callback_data for row in rows], [None, None, "guide"])
        self.assertEqual(rows[1][0].url, "https://t.me/mmarsellus")
        self.assertIn("автоматически", edit.args[0])
        self.assertNotIn("я оплатил", edit.args[0].lower())
        url = urlsplit(rows[0][0].url)
        self.assertEqual((url.scheme, url.netloc), ("https", "yoomoney.ru"))
        params = parse_qs(url.query)
        self.assertEqual(params["sum"], ["1990"])
        self.assertEqual(params["receiver"], ["test-wallet"])
        label = params["label"][0]
        self.assertEqual((await db.get_latest_payment(42))["label"], label)
        await join_request.handle_join_request(self.join)
        self.join.decline.assert_awaited_once()
        self.bot.create_chat_invite_link.assert_not_awaited()
        self.assertFalse((await db.get_user(42))["purchased_guide"])
        async with TestClient(TestServer(create_web_app(self.bot))) as client:
            for _ in range(2):
                response = await client.post("/yoomoney/notify", data=signed_payload(label=label))
                self.assertEqual(await response.text(), "ok")
        self.bot.create_chat_invite_link.assert_awaited_once()
        self.assertTrue(self.bot.create_chat_invite_link.await_args.kwargs["creates_join_request"])
        self.assertEqual((await db.get_latest_payment(42))["delivery_status"], "sent")
        await join_request.handle_join_request(self.join)
        self.join.approve.assert_awaited_once()
        await guide.initiate_payment(self.cb, self.bot)
        self.cb.message.edit_text.assert_awaited_once()  # No second checkout.
        with sqlite3.connect(config.DB_PATH) as c:
            self.assertEqual(c.execute("select count(*) from payments").fetchone()[0], 1)
        s = await admin.get_full_stats()
        for key in ("new_today", "active_today", "payment_init", "purchased", "total"):
            self.assertEqual(s[key], 1, key)
        self.assertEqual(s["rev_today"], 1990)
        self.assertEqual(s["rev_total"], 1990)
        await admin.cmd_stats(self.cb.message)
        replies = self.cb.message.answer.await_count
        self.user.id = config.ADMIN_ID
        await admin.cmd_stats(self.cb.message)
        self.assertEqual(self.cb.message.answer.await_count, replies + 1)
        self.assertIn("1 990", self.cb.message.answer.await_args.args[0])

    async def test_legacy_button_disappears_without_creating_payment_or_access(self):
        message = AsyncMock(spec=Message)
        message.edit_text = AsyncMock()
        self.cb.message = message
        await guide.retire_legacy_payment_button(self.cb)
        self.cb.answer.assert_awaited_once()
        message.edit_text.assert_awaited_once()
        edit = message.edit_text.await_args
        self.assertIn("автоматически", edit.args[0])
        rows = edit.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([len(row) for row in rows], [1, 1])
        self.assertEqual(rows[0][0].url, "https://t.me/mmarsellus")
        self.assertEqual(rows[1][0].callback_data, "guide")
        self.assertIsNone(await db.get_latest_payment(42))
        self.assertFalse((await db.get_user(42))["purchased_guide"])
        self.bot.create_chat_invite_link.assert_not_awaited()

    async def test_ipv4_and_deep_link(self):
        session = telegram_session()
        try:
            self.assertEqual(session._connector_init["family"], socket.AF_INET)
        finally:
            await session.close()
        self.cb.message.text = "/start ultimate_guide"
        await main_menu.cmd_start(self.cb.message, self.state, self.bot)
        self.assertEqual((await admin.get_full_stats())["opened_guide"], 1)
        self.assertEqual(self.bot.send_message.await_args.kwargs["reply_markup"]
                         .inline_keyboard[0][0].callback_data, "guide_buy")

    async def test_closed_checkout_and_unconfirmed_order(self):
        with patch.object(config, "PAYMENTS_READY", False):
            await guide.initiate_payment(self.cb, self.bot)
        with patch.object(config, "YOOMONEY_SECRET", ""):
            await guide.initiate_payment(self.cb, self.bot)
        self.assertIsNone(await db.get_latest_payment(42))
        await db.create_payment(42, 1990, "ultimate_guide", "closed")
        with sqlite3.connect(config.DB_PATH) as conn:
            conn.execute("UPDATE payments SET status='cancelled'")
        self.assertIsNone(await db.confirm_payment("closed", "op"))
        self.assertFalse((await db.get_user(42))["purchased_guide"])

    async def test_retry_preserves_paid_access_and_single_invite(self):
        await db.create_payment(42, 1990, "ultimate_guide", "order")
        await db.confirm_payment("order", "op")
        self.bot.send_message.side_effect = [TimeoutError(), None]
        with self.assertLogs("utils.payment_delivery", level="ERROR"):
            self.assertFalse(await deliver_paid_access(self.bot, "order"))
        self.assertTrue((await db.get_user(42))["purchased_guide"])
        self.bot.send_message.side_effect = None
        results = await asyncio.gather(*(deliver_paid_access(self.bot, "order") for _ in range(2)))
        self.assertEqual(sum(results), 1)
        self.bot.create_chat_invite_link.assert_awaited_once()
        self.assertEqual((await db.get_latest_payment(42))["delivery_status"], "sent")

    async def test_free_guide_and_legacy_button(self):
        pdf = self.tmp / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        with patch.object(start_rf, "_get_full_quality_guide", return_value=pdf):
            await start_rf.send_free_guide(self.cb, self.bot, self.state)
            await start_rf.legacy_start_rf(self.cb, self.bot, self.state)
        self.assertEqual(self.bot.send_document.await_count, 2)
        self.assertEqual(self.bot.send_document.await_args.args[1].path, pdf)
        stats = await admin.get_full_stats()
        self.assertEqual((stats["free_opened"], stats["free_sent"]), (1, 1))
