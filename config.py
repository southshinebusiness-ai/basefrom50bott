"""
Конфигурация бота.
Все секреты читаются из .env файла / переменных окружения.
"""
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from dotenv import load_dotenv
load_dotenv()


def _db_path() -> str:
    """Возвращает постоянный путь к SQLite.

    Railway автоматически задаёт RAILWAY_VOLUME_MOUNT_PATH, если к сервису
    подключён Volume. В этом случае база хранится внутри Volume и переживает
    redeploy/restart. Локально остаётся старый путь data/bot.db.
    DB_PATH можно переопределить вручную при необходимости.
    """
    explicit_path = os.getenv("DB_PATH")
    if explicit_path:
        return explicit_path

    volume_mount = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume_mount:
        return os.path.join(volume_mount, "bot.db")

    return "data/bot.db"


def _document_url(name: str, fallback: str) -> str:
    value = os.getenv(name, "").strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return fallback


@dataclass
class Config:
    # Токен бота от @BotFather
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
    # Telegram ID админа
    ADMIN_ID: int = int(os.getenv("ADMIN_ID") or "0")
    # Username основного канала для проверки подписки
    MAIN_CHANNEL_USERNAME: str = os.getenv("MAIN_CHANNEL_USERNAME", "basefrom50")
    # ID закрытого канала с материалами ULTIMATE GUIDE
    PRIVATE_CHANNEL_ID: int = int(os.getenv("PRIVATE_CHANNEL_ID") or "0")
    # Payment checkout stays disabled until HTTPS and YooMoney notifications are verified.
    PAYMENTS_READY: bool = os.getenv("PAYMENTS_READY", "0").strip().lower() in ("1", "true", "yes")
    # YooMoney
    YOOMONEY_WALLET: str = os.getenv("YOOMONEY_WALLET", "").strip()
    YOOMONEY_TOKEN: str = os.getenv("YOOMONEY_TOKEN", "")
    YOOMONEY_SECRET: str = os.getenv("YOOMONEY_SECRET", "")
    OFFER_URL: str = _document_url(
        "OFFER_URL", "https://telegra.ph/Publichnaya-oferta--BAZA-OT-FIFTI-12-15"
    )
    PRIVACY_URL: str = _document_url(
        "PRIVACY_URL", "https://telegra.ph/Politika-konfidencialnosti--BAZA-OT-FIFTI-12-15"
    )
    AUTHOR_LINK: str = "https://t.me/mmarsellus"
    # Цены — читается из переменной PRICE_ULTIMATE_GUIDE
    PRICE_ULTIMATE_GUIDE: int = int(os.getenv("PRICE_ULTIMATE_GUIDE", "1990"))
    # Курс доллара для расчёта доставки (3.5$/кг)
    DOLLAR_RATE: float = float(os.getenv("DOLLAR_RATE", "80.5"))
    YUAN_RATE:   float = float(os.getenv("YUAN_RATE", "12.0"))
    # Ссылки
    PERSONAL_LINK: str = "https://t.me/basefrom50man"
    MAIN_CHANNEL_LINK: str = "https://t.me/basefrom50"
    REVIEWS_CHANNEL_LINK: str = "https://t.me/basefrom50otz"
    YOUTUBE_LINK: str = os.getenv("YOUTUBE_LINK", "")
    TIKTOK_LINK: str = os.getenv("TIKTOK_LINK", "")
    # База данных: Railway Volume -> <mount>/bot.db, локально -> data/bot.db
    DB_PATH: str = _db_path()
    # HTTP-сервер доступен только локально, публичный HTTPS отдаёт reverse proxy.
    WEB_BIND_HOST: str = os.getenv("WEB_BIND_HOST", "127.0.0.1")
    # Порт для веб-сервера
    PORT: int = int(os.getenv("PORT", "8080"))

config = Config()
