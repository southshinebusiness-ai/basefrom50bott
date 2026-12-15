"""Read-only checks on a candidate or installed build. Never poll for updates."""
import asyncio
import os
import socket
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.getcwd())

from config import config
from handlers import admin, guide, main_menu, start_rf
from main import Bot, telegram_session
from utils.helpers import generate_yoomoney_link
from utils.keyboards import payment_buttons


def check_bundle():
    # Build from repository parts into a fresh cache, even if a cached PDF exists.
    with tempfile.TemporaryDirectory() as tmp:
        start_rf.FULL_QUALITY_CACHE_PATH = Path(tmp) / "guide.pdf"
        assert start_rf._get_full_quality_guide() is not None
    assert main_menu.BANNER.read_bytes().startswith(b"\xff\xd8\xff")
    screen = guide.checkout_text()
    assert config.OFFER_URL in screen and config.PRIVACY_URL in screen
    assert f"{config.PRICE_ULTIMATE_GUIDE:,}".replace(",", " ") + " ₽" in screen
    link = generate_yoomoney_link(config.PRICE_ULTIMATE_GUIDE, "preview", config.YOOMONEY_WALLET)
    rows = payment_buttons(link).inline_keyboard
    target = urlsplit(rows[0][0].url)
    assert target.scheme == "https" and target.netloc == "yoomoney.ru"
    query = parse_qs(target.query, keep_blank_values=True)
    assert query["sum"] == [str(config.PRICE_ULTIMATE_GUIDE)]
    assert query["receiver"] == [config.YOOMONEY_WALLET] and query["label"] == ["preview"]
    assert [len(row) for row in rows] == [1, 1, 1]
    assert [row[0].callback_data for row in rows] == [None, None, "guide"]
    assert rows[1][0].url == config.AUTHOR_LINK
    assert "автоматически" in screen and "я оплатил" not in screen.lower()


async def check_live(snapshot):
    assert config.BOT_TOKEN and config.ADMIN_ID and config.PRIVATE_CHANNEL_ID
    assert config.PAYMENTS_READY and config.YOOMONEY_WALLET and config.YOOMONEY_SECRET
    assert config.PRICE_ULTIMATE_GUIDE == 1990
    assert config.WEB_BIND_HOST == "127.0.0.1" and config.PORT == 8080
    assert Path(config.DB_PATH).resolve(strict=True) == Path("/opt/bot/data/bot.db")
    assert snapshot.is_file()
    config.DB_PATH = str(snapshot)
    stats = await admin.get_full_stats()
    with sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True) as db:
        for field, query in {
            "total": "count(*) from users",
            "purchased": "count(*) from users where purchased_guide=1",
            "rev_total": "coalesce(sum(amount),0) from payments where status in ('success','completed')",
            "payment_init": "count(distinct user_id) from events where event_type='payment_initiated'",
            "free_sent": "count(distinct user_id) from events where event_type='free_guide_sent'",
        }.items():
            assert stats[field] == db.execute("select " + query).fetchone()[0]
    session = telegram_session()
    assert session._connector_init["family"] == socket.AF_INET
    bot = Bot(config.BOT_TOKEN, session=session)
    try:
        me = await bot.get_me()
        assert me.username.lower() == "basefrom50bot"
        assert not (await bot.get_webhook_info()).url
        role = await bot.get_chat_member(chat_id=config.PRIVATE_CHANNEL_ID, user_id=me.id)
        assert getattr(role, "can_invite_users", False)
    finally:
        await session.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit(2)
    check_bundle()
    if len(sys.argv) > 1:
        asyncio.run(asyncio.wait_for(check_live(Path(sys.argv[1])), 35))
    print("BUNDLE_OK")
