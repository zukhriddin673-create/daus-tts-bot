import asyncio
import logging
import os
from io import BytesIO

import edge_tts
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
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

USER_STATE: dict[int, dict[str, str]] = {}
AUDIO_CACHE: dict[tuple[str, str], bytes] = {}
TTS_SEMAPHORE = asyncio.Semaphore(3)


def main_menu() -> RKM:
    return RKM(
        keyboard=[
            [KB(text="🇰🇿 Қазақша"), KB(text="🇷🇺 Орысша")],
        ],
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


async def synth_tts(text: str, voice: str, retries: int = 3) -> bytes:
    cache_key = (text, voice)
    if cache_key in AUDIO_CACHE:
        return AUDIO_CACHE[cache_key]

    async with TTS_SEMAPHORE:
        if cache_key in AUDIO_CACHE:
            return AUDIO_CACHE[cache_key]

        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                async def _generate() -> bytes:
                    communicate = edge_tts.Communicate(text=text, voice=voice)
                    buf = BytesIO()
                    async for chunk in communicate.stream():
                        if chunk.get("type") == "audio":
                            buf.write(chunk["data"])
                    data = buf.getvalue()
                    if not data:
                        raise RuntimeError("Empty audio stream from edge_tts")
                    return data

                audio_bytes = await asyncio.wait_for(_generate(), timeout=20)
                AUDIO_CACHE[cache_key] = audio_bytes
                if len(AUDIO_CACHE) > 300:
                    AUDIO_CACHE.pop(next(iter(AUDIO_CACHE)))
                return audio_bytes
            except Exception as err:
                last_error = err
                logging.exception(
                    "EDGE_TTS_FAILED attempt=%s/%s voice=%s",
                    attempt,
                    retries,
                    voice,
                )
                if attempt < retries:
                    await asyncio.sleep(1.5 * attempt)

        raise RuntimeError(f"TTS failed after {retries} attempts") from last_error


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    USER_STATE.setdefault(
        message.from_user.id,
        {"lang": "🇰🇿 Қазақша", "voice": "kk-KZ-DauletNeural"},
    )
    await message.answer("Тілді таңда:", reply_markup=main_menu())


@dp.message(F.text.in_(VOICES.keys()))
async def pick_lang(message: Message) -> None:
    lang = message.text
    state = USER_STATE.setdefault(
        message.from_user.id,
        {"lang": lang, "voice": list(VOICES[lang].values())[0]},
    )
    state["lang"] = lang
    await message.answer(f"{lang} таңдалды. Кім айтатынын таңда:", reply_markup=voices_menu(lang))


@dp.message(F.text == "🏠 Басты мәзір")
async def back_menu(message: Message) -> None:
    await message.answer("Басты мәзір:", reply_markup=main_menu())


@dp.message(F.text)
async def handle_text(message: Message) -> None:
    user_id = message.from_user.id
    state = USER_STATE.setdefault(
        user_id,
        {"lang": "🇰🇿 Қазақша", "voice": "kk-KZ-DauletNeural"},
    )
    text = message.text.strip()

    for lang, voices in VOICES.items():
        if text in voices:
            state["lang"] = lang
            state["voice"] = voices[text]
            await message.answer(
                f"✅ Дауыс таңдалды: {text}\nЕнді мәтін жібер (макс. 800 таңба).",
                reply_markup=main_menu(),
            )
            return

    if len(text) > 800:
        await message.answer("Мәтін 800 таңбадан аспауы керек.")
        return

    wait_msg = None
    if TTS_SEMAPHORE.locked():
        wait_msg = await message.answer("⏳ Кезекте тұр, сәл күт...")

    try:
        audio = await synth_tts(text=text, voice=state["voice"])
        await message.answer_voice(voice=BF(audio, filename="tts.mp3"))
    except Exception:
        await message.answer(
            "⚠️ TTS уақытша жауап бермеді, сәлден соң қайтала.\n"
            "Қате қайталанса, админге жаз: @coalfmcrwwqxcrr"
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
