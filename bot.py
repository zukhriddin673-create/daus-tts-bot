import os
import asyncio
from io import BytesIO

import edge_tts
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    ReplyKeyboardMarkup as RKM,
    KeyboardButton as KB,
    BufferedInputFile as BF,
)

TOKEN = os.getenv(
    "BOT_TOKEN",
    "8872425093:AAF8I4cBxIV_T9afnjWsBgCFneCDlmFiPQY",
).strip()

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "coalfmcrwwqxcrr").lstrip("@")

bot = Bot(TOKEN)
dp = Dispatcher()

SEM = asyncio.Semaphore(2)
MAX_CHARS = 800

START_TEXT = (
    "🎙 Сәлем! Қош келдің!\n\n"
    "Бұл — ресми озвучка боты 🎧\n"
    "Мәтініңді жаз, бот оны бірнеше секундта дауысқа айналдырып, дайын аудио жібереді.\n\n"
    "🗣 Тілдер: қазақша, орысша, өзбекше, ағылшынша\n"
    "👩🏻 👨🏻 Әйел және ер дауысы\n"
    "🎬 YouTube, Shorts, TikTok видеоларына ыңғайлы\n\n"
    "💯 Толығымен тегін!\n"
    "👇 Төменнен тіл таңда да, мәтін жібер (макс. 800 таңба)."
)

HELP_TEXT = (
    "ℹ️ Көмек\n\n"
    "1. Тілді таңда (Қазақша / Орысша / Өзбекше / Ағылшынша).\n"
    "2. Кім айтатынын таңда (әйел немесе ер дауысы).\n"
    "3. Қажет болса пресетті ауыстыр (Сергек / Әдемі / Қалыпты).\n"
    "4. Мәтін жібер (макс. 800 таңба).\n\n"
    f"⚠️ Боттан қате байқасаңыз, админге жазыңыз: @{ADMIN_USERNAME}"
)

LANGS = {
    "🇰🇿 Қазақша": "kk",
    "🇷🇺 Орысша": "ru",
    "🇺🇿 Өзбекше": "uz",
    "🇬🇧 Ағылшынша": "en",
}

VOICES_BY_LANG = {
    "kk": {
        "👩🏻 Айгүл": "kk-KZ-AigulNeural",
        "👨🏻 Дәулет": "kk-KZ-DauletNeural",
    },
    "ru": {
        "👩🏻 Светлана": "ru-RU-SvetlanaNeural",
        "👨🏻 Дмитрий": "ru-RU-DmitryNeural",
    },
    "uz": {
        "👩🏻 Мадина": "uz-UZ-MadinaNeural",
        "👨🏻 Сардор": "uz-UZ-SardorNeural",
    },
    "en": {
        "👩🏻 Ария": "en-US-AriaNeural",
        "👨🏻 Крис": "en-US-ChristopherNeural",
    },
}

ALL_VOICE_LABELS = {
    label: voice_id
    for voices in VOICES_BY_LANG.values()
    for label, voice_id in voices.items()
}

PRESETS = {
    "⚡ Сергек": ("+15%", "+2Hz"),
    "✨ Әдемі": ("+5%", "+4Hz"),
    "🎚 Қалыпты": ("+0%", "+0Hz"),
}

MAIN_MENU = RKM(
    keyboard=[
        [KB(text="🇰🇿 Қазақша"), KB(text="🇷🇺 Орысша")],
        [KB(text="🇺🇿 Өзбекше"), KB(text="🇬🇧 Ағылшынша")],
        [KB(text="⚡ Сергек"), KB(text="✨ Әдемі"), KB(text="🎚 Қалыпты")],
    ],
    resize_keyboard=True,
)

user_state = {}


def get_state(uid: int):
    return user_state.setdefault(
        uid,
        {
            "lang": "kk",
            "voice_label": "👩🏻 Айгүл",
            "voice": "kk-KZ-AigulNeural",
            "preset": "⚡ Сергек",
        },
    )


def voices_menu(lang: str) -> RKM:
    items = list(VOICES_BY_LANG[lang].keys())
    return RKM(
        keyboard=[
            [KB(text=items[0]), KB(text=items[1])],
            [KB(text="⬅️ Тілдерге оралу")],
        ],
        resize_keyboard=True,
    )


@dp.message(CommandStart())
async def start(m: types.Message):
    st = get_state(m.from_user.id)
    await m.answer(
        f"{START_TEXT}\n\n"
        f"Қазіргі дауыс: {st['voice_label']} | Пресет: {st['preset']}",
        reply_markup=MAIN_MENU,
    )


@dp.message(Command("help"))
async def help_cmd(m: types.Message):
    await m.answer(HELP_TEXT, reply_markup=MAIN_MENU)


@dp.message(F.text.in_(LANGS.keys()))
async def pick_lang(m: types.Message):
    lang = LANGS[m.text]
    st = get_state(m.from_user.id)
    st["lang"] = lang
    await m.answer(
        f"{m.text} таңдалды. Кім айтатынын таңда:",
        reply_markup=voices_menu(lang),
    )


@dp.message(F.text == "⬅️ Тілдерге оралу")
async def back_to_langs(m: types.Message):
    await m.answer("Тілді немесе пресетті таңда:", reply_markup=MAIN_MENU)


@dp.message(F.text.in_(ALL_VOICE_LABELS.keys()))
async def pick_voice(m: types.Message):
    st = get_state(m.from_user.id)
    st["voice_label"] = m.text
    st["voice"] = ALL_VOICE_LABELS[m.text]
    await m.answer(
        f"✅ Дауыс таңдалды: {m.text}\nЕнді мәтін жібер (макс. {MAX_CHARS} таңба).",
        reply_markup=MAIN_MENU,
    )


@dp.message(F.text.in_(PRESETS.keys()))
async def pick_preset(m: types.Message):
    st = get_state(m.from_user.id)
    st["preset"] = m.text
    await m.answer(f"✅ Пресет таңдалды: {m.text}", reply_markup=MAIN_MENU)


@dp.message(F.text)
async def speak(m: types.Message):
    text = m.text.strip()
    if len(text) > MAX_CHARS:
        return await m.answer(
            f"⚠️ Мәтін тым ұзын. {MAX_CHARS} таңбаға дейін қысқартып жібер."
        )

    st = get_state(m.from_user.id)
    rate, pitch = PRESETS[st["preset"]]
    wait = await m.answer("🎧 Дыбыс дайындалып жатыр...")

    audio_bytes = bytearray()
    async with SEM:
        for attempt in range(3):
            try:
                audio_bytes.clear()
                comm = edge_tts.Communicate(
                    text=text,
                    voice=st["voice"],
                    rate=rate,
                    pitch=pitch,
                )
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        audio_bytes.extend(chunk["data"])
                if audio_bytes:
                    break
            except Exception:
                await asyncio.sleep(1.5 * (attempt + 1))

    try:
        await wait.delete()
    except Exception:
        pass

    if not audio_bytes:
        return await m.answer(
            "⚠️ TTS уақытша жауап бермеді, сәлден соң қайтала.\n"
            f"Қате қайталанса, админге жаз: @{ADMIN_USERNAME}"
        )

    buf = BytesIO(bytes(audio_bytes))
    await m.answer_voice(
        BF(buf.getvalue(), filename="voice.mp3"),
        caption=f"{st['voice_label']} • {st['preset']}",
    )


async def main():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="OK"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
