import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import edge_tts
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile as BF,
    KeyboardButton as KB,
    Message,
    ReplyKeyboardMarkup as RKM,
)
from aiohttp import web

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "10000"))
ADMIN_CONTACT = "@coalfmcrwwqxcrr"
STATS_FILE = Path(os.getenv("STATS_FILE", "bot_stats.json"))


def parse_admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS", "")
    ids: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


ADMIN_IDS: set[int] = parse_admin_ids()

VOICES = {
    "🇰🇿 Қазақша": {
        "Дәулет": "kk-KZ-DauletNeural",
        "Айгүл": "kk-KZ-AigulNeural",
    },
    "🇷🇺 Орысша": {
        "Дмитрий": "ru-RU-DmitryNeural",
        "Светлана": "ru-RU-SvetlanaNeural",
    },
}

VOICE_STYLE: dict[str, tuple[str, str]] = {
    "kk-KZ-DauletNeural": ("-8%", "-2Hz"),
    "kk-KZ-AigulNeural": ("-6%", "+2Hz"),
    "ru-RU-DmitryNeural": ("+0%", "+0Hz"),
    "ru-RU-SvetlanaNeural": ("+0%", "+0Hz"),
}

USER_STATE: dict[int, dict[str, str]] = {}
AUDIO_CACHE: dict[tuple[str, str], bytes] = {}
TTS_SEMAPHORE = asyncio.Semaphore(2)
BROADCAST_WAITING: set[int] = set()
STATS_LOCK = asyncio.Lock()


def _today_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load_stats() -> dict:
    default = {
        "users": {},
        "total_tts": 0,
        "daily_tts": {},
    }
    if not STATS_FILE.exists():
        return default
    try:
        data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        data.setdefault("users", {})
        data.setdefault("total_tts", 0)
        data.setdefault("daily_tts", {})
        return data
    except Exception:
        logging.exception("STATS_LOAD_FAILED")
        return default


STATS: dict = load_stats()


def save_stats() -> None:
    try:
        tmp = STATS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(STATS, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATS_FILE)
    except Exception:
        logging.exception("STATS_SAVE_FAILED")


async def record_user(user_id: int, username: str | None = None) -> None:
    async with STATS_LOCK:
        uid = str(user_id)
        now = datetime.now(timezone.utc).isoformat()
        entry = STATS["users"].get(uid, {})
        entry.setdefault("first_seen", now)
        entry["last_seen"] = now
        if username:
            entry["username"] = username
        STATS["users"][uid] = entry
        save_stats()


async def record_tts() -> None:
    async with STATS_LOCK:
        day = _today_key()
        STATS["total_tts"] = int(STATS.get("total_tts", 0)) + 1
        STATS["daily_tts"][day] = int(STATS["daily_tts"].get(day, 0)) + 1
        save_stats()


def is_admin(user_id: int | None) -> bool:
    return bool(user_id and user_id in ADMIN_IDS)


def main_menu() -> RKM:
    return RKM(
        keyboard=[[KB(text="🇰🇿 Қазақша"), KB(text="🇷🇺 Орысша")]],
        resize_keyboard=True,
    )


def voices_menu(lang: str) -> RKM:
    names = list(VOICES[lang].keys())
    return RKM(
        keyboard=[
            [KB(text=names[0]), KB(text=names[1])],
            [KB(text="🏠 Басты мәзір")],
        ],
        resize_keyboard=True,
    )


def admin_menu() -> RKM:
    return RKM(
        keyboard=[
            [KB(text="📢 Барлығына хабарлама жіберу")],
            [KB(text="🏠 Басты мәзір")],
        ],
        resize_keyboard=True,
    )


def broadcast_cancel_menu() -> RKM:
    return RKM(
        keyboard=[[KB(text="❌ Таратуды тоқтату")]],
        resize_keyboard=True,
    )


def split_text(text: str, max_len: int = 450) -> list[str]:
    text = text.strip()
    if len(text) <= max_len:
        return [text]

    parts: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_len:
            parts.append(remaining)
            break

        chunk = remaining[:max_len]
        split_at = max(
            chunk.rfind("\n"),
            chunk.rfind(". "),
            chunk.rfind("! "),
            chunk.rfind("? "),
        )
        if split_at == -1:
            split_at = chunk.rfind(" ")
        if split_at <= 0:
            split_at = max_len
        else:
            split_at += 1

        parts.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()

    return [p for p in parts if p]


async def synth_tts(text: str, voice: str, retries: int = 3) -> bytes:
    rate, pitch = VOICE_STYLE.get(voice, ("+0%", "+0Hz"))
    cache_key = (text, f"{voice}|{rate}|{pitch}")
    if cache_key in AUDIO_CACHE:
        return AUDIO_CACHE[cache_key]

    async with TTS_SEMAPHORE:
        if cache_key in AUDIO_CACHE:
            return AUDIO_CACHE[cache_key]

        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                async def _generate() -> bytes:
                    communicate = edge_tts.Communicate(
                        text=text,
                        voice=voice,
                        rate=rate,
                        pitch=pitch,
                    )
                    buf = BytesIO()
                    async for chunk in communicate.stream():
                        if chunk.get("type") == "audio":
                            buf.write(chunk["data"])
                    data = buf.getvalue()
                    if not data:
                        raise RuntimeError("Empty audio stream from edge_tts")
                    return data

                audio_bytes = await asyncio.wait_for(_generate(), timeout=35)
                AUDIO_CACHE[cache_key] = audio_bytes
                if len(AUDIO_CACHE) > 300:
                    AUDIO_CACHE.pop(next(iter(AUDIO_CACHE)))
                return audio_bytes
            except Exception as err:
                last_error = err
                logging.exception(
                    "EDGE_TTS_FAILED attempt=%s/%s voice=%s len=%s",
                    attempt,
                    retries,
                    voice,
                    len(text),
                )
                if attempt < retries:
                    await asyncio.sleep(1.5 * attempt)

        raise RuntimeError(f"TTS failed after {retries} attempts") from last_error


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    user = message.from_user
    await record_user(user.id, user.username)
    USER_STATE.setdefault(
        user.id,
        {"lang": "🇰🇿 Қазақша", "voice": "kk-KZ-DauletNeural"},
    )
    await message.answer(
        "🎙 DausLab TTS — мәтінді дауысқа айналдыратын бот.\n\n"
        "• 450 таңбаға дейін — 1 аудио\n"
        "• Одан ұзын мәтін — сөйлем бойынша бірнеше аудиоға бөлінеді\n\n"
        "Тілді таңда:",
        reply_markup=main_menu(),
    )


@dp.message(Command("help"))
async def cmd_help(message: Message) -> None:
    user = message.from_user
    await record_user(user.id, user.username)
    await message.answer(
        "Тілді → дауысты таңда да, мәтін жібер. Ұзын мәтін өзі бөлінеді.\n"
        f"Админ: {ADMIN_CONTACT}\n"
        "Егер боттан қандай да бір ақау байқасаңыздар, админге жазыңыздар.",
        reply_markup=main_menu(),
    )


@dp.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    user = message.from_user
    await record_user(user.id, user.username)
    if not is_admin(user.id):
        await message.answer(
            f"Бұл бөлім тек админге арналған.\nАдмин: {ADMIN_CONTACT}",
            reply_markup=main_menu(),
        )
        return

    total_users = len(STATS.get("users", {}))
    today = _today_key()
    today_users = sum(
        1
        for u in STATS.get("users", {}).values()
        if str(u.get("last_seen", "")).startswith(today)
    )
    total_tts = int(STATS.get("total_tts", 0))
    today_tts = int(STATS.get("daily_tts", {}).get(today, 0))

    await message.answer(
        "📊 **Админ панель**\n\n"
        f"• Жалпы қолданушылар: **{total_users}**\n"
        f"• Бүгін белсенді: **{today_users}**\n"
        f"• Барлық дыбысталған мәтін: **{total_tts}**\n"
        f"• Бүгінгі дыбыстау: **{today_tts}**\n\n"
        "Төмендегі батырма арқылы барлығына хабарлама жібере аласың:",
        reply_markup=admin_menu(),
    )


@dp.message(F.text == "📢 Барлығына хабарлама жіберу")
async def start_broadcast(message: Message) -> None:
    user = message.from_user
    if not is_admin(user.id):
        await message.answer(f"Рұқсат жоқ. Админ: {ADMIN_CONTACT}", reply_markup=main_menu())
        return
    BROADCAST_WAITING.add(user.id)
    await message.answer(
        "✍️ Барлық қолданушыға жіберілетін хабарлама мәтінін жаз.\n"
        "Болдырмау үшін «❌ Таратуды тоқтату» батырмасын бас.",
        reply_markup=broadcast_cancel_menu(),
    )


@dp.message(F.text == "❌ Таратуды тоқтату")
async def cancel_broadcast(message: Message) -> None:
    BROADCAST_WAITING.discard(message.from_user.id)
    await message.answer("Тарату тоқтатылды.", reply_markup=admin_menu())


@dp.message(F.text.in_(VOICES.keys()))
async def pick_lang(message: Message) -> None:
    user = message.from_user
    await record_user(user.id, user.username)
    lang = message.text
    state = USER_STATE.setdefault(
        user.id,
        {"lang": lang, "voice": list(VOICES[lang].values())[0]},
    )
    state["lang"] = lang
    await message.answer(f"{lang} таңдалды. Кім айтатынын таңда:", reply_markup=voices_menu(lang))


@dp.message(F.text == "🏠 Басты мәзір")
async def back_menu(message: Message) -> None:
    BROADCAST_WAITING.discard(message.from_user.id)
    await message.answer("Басты мәзір:", reply_markup=main_menu())


@dp.message(F.text)
async def handle_text(message: Message) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return

    user = message.from_user
    user_id = user.id
    await record_user(user_id, user.username)

    if user_id in BROADCAST_WAITING and is_admin(user_id):
        BROADCAST_WAITING.discard(user_id)
        user_ids = [int(uid) for uid in STATS.get("users", {}).keys()]
        sent = 0
        failed = 0
        status_msg = await message.answer(
            f"📤 Тарату басталды ({len(user_ids)} адам)..."
        )
        for target_id in user_ids:
            try:
                await message.bot.send_message(chat_id=target_id, text=text)
                sent += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)

        await status_msg.edit_text(
            f"✅ Тарату аяқталды.\n• Жетті: {sent}\n• Қате/бұғатталған: {failed}"
        )
        await message.answer("Админ панель:", reply_markup=admin_menu())
        return

    state = USER_STATE.setdefault(
        user_id,
        {"lang": "🇰🇿 Қазақша", "voice": "kk-KZ-DauletNeural"},
    )

    for lang, voices in VOICES.items():
        if text in voices:
            state["lang"] = lang
            state["voice"] = voices[text]
            await message.answer(
                f"✅ Дауыс таңдалды: {text}\n\n"
                "Енді мәтін жібер — 450 таңбадан асса, бірнеше аудиоға бөлінеді.",
                reply_markup=main_menu(),
            )
            return

    parts = split_text(text, max_len=450)
    wait_msg = None
    if TTS_SEMAPHORE.locked() or len(parts) > 1:
        wait_msg = await message.answer(
            f"⏳ {len(parts)} бөлікке бөлініп дайындалуда, сәл күт..."
            if len(parts) > 1
            else "⏳ Кезекте тұр, сәл күт..."
        )

    try:
        total = len(parts)
        for i, part in enumerate(parts, start=1):
            audio = await synth_tts(text=part, voice=state["voice"])
            caption = f"Бөлік {i}/{total}" if total > 1 else None
            await message.answer_voice(
                voice=BF(audio, filename=f"tts_{i}.mp3"),
                caption=caption,
            )
            await record_tts()
            if i < total:
                await asyncio.sleep(0.7)
    except Exception:
        await message.answer(
            "⚠️ TTS уақытша жауап бермеді, сәлден соң қайтала.\n"
            f"Қате қайталанса, админге жаз: {ADMIN_CONTACT}"
        )
    finally:
        if wait_msg:
            try:
                await wait_msg.delete()
            except Exception:
                pass


async def health_check(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def main() -> None:
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing")

    bot = Bot(token=TOKEN)
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    logging.info("Starting polling on port %s", PORT)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
