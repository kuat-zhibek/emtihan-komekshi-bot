"""
Емтихан көмекшісі — Telegram-бот.

Қалай жұмыс істейді:
1. Студент бір немесе бірнеше конспект жібереді (мәтін, PDF, DOCX немесе фото).
2. «✅ Дайын» батырмасын басады.
3. ЖИ барлық конспектіні оқып, тақырыпты қысқаша түсіндіреді.
4. ЖИ осы түсіндірме бойынша 5 тест сұрағын жасайды (Telegram quiz).
5. Соңында бот нәтижені көрсетеді (мысалы, 4/5).
"""

import io
import logging
import os

import docx
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.constants import ChatAction, PollType
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PollAnswerHandler,
    filters,
)

load_dotenv()
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

MAX_MATERIALS = 10  # бір рет қанша конспект жіберуге болады

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

client = genai.Client(api_key=GEMINI_API_KEY)

DONE_BUTTON = "✅ Дайын / Готово"
CLEAR_BUTTON = "🗑 Тазалау / Очистить"
KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton(DONE_BUTTON), KeyboardButton(CLEAR_BUTTON)]],
    resize_keyboard=True,
)


# ---------- 1-қадам: ЖИ конспектілерді түсіндіреді ----------

EXPLAIN_PROMPT = """Сен — «Емтихан көмекшісі», студенттерге емтиханға дайындалуға көмектесетін ассистентсің.
Пайдаланушы саған бір немесе бірнеше конспект жіберді (мәтін, PDF, Word файл немесе дәптердің фотосы).

Тапсырма:
1. Барлық конспектіні мұқият оқы және негізгі тақырыпты анықта.
2. Барлық материалды біріктіріп, тақырыпты қарапайым тілмен қысқаша түсіндір
   (8–12 сөйлем), студент бір рет оқып түсінетіндей.
3. 3–6 негізгі ұғымды немесе фактіні бөліп көрсет.

Ережелер:
- Тек конспектідегі ақпаратқа сүйен, ойдан факт қоспа.
- Конспект қай тілде жазылса, жауапты да сол тілде жаз (қазақша, орысша немесе ағылшынша).
- Егер жіберілген нәрсе оқу материалы болмаса (сәлемдесу, кездейсоқ сурет),
  is_study_material = false қой, ал қалған өрістерді бос қалдыр."""


class Explanation(BaseModel):
    is_study_material: bool
    topic: str
    summary: str
    key_points: list[str]


# ---------- 2-қадам: ЖИ түсіндірме бойынша тест жасайды ----------

QUIZ_PROMPT = """Сен — «Емтихан көмекшісі». Төменде студентке берілген тақырып түсіндірмесі бар.
Осы түсіндірме бойынша ғана дәл 5 тест сұрағын жаса.

Ережелер:
- Сұрақтар тек түсіндірмедегі ақпаратқа негізделсін, басқа фактілерді қоспа.
- Әр сұрақтың 4 жауап нұсқасы бар, тек біреуі дұрыс. Қате нұсқалар сенімді көрінсін.
- Дұрыс жауаптың орнын әр сұрақта әртүрлі қой (correct_index: 0–3).
- Әр сұраққа неге бұл жауап дұрыс екенін бір сөйлеммен түсіндір.
- Түсіндірме қай тілде болса, сұрақтарды да сол тілде жаз.
- Сұрақ 250 таңбадан, әр нұсқа 90 таңбадан, түсіндірме 180 таңбадан аспасын."""


class Question(BaseModel):
    question: str
    options: list[str]
    correct_index: int
    explanation: str


class Quiz(BaseModel):
    questions: list[Question]


async def ask_gemini(contents: list, prompt: str, schema):
    response = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=prompt,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.4,
        ),
    )
    return response.parsed


# ---------- Тест нәтижесін сақтау (жадта) ----------
# poll_id -> {"chat_id", "correct", "quiz_id"}
POLLS = {}
# quiz_id -> {"total", "answered", "right"}
QUIZZES = {}


# ---------- Командалар ----------

WELCOME = (
    "Сәлем! Мен — Емтихан көмекшісі 📚\n\n"
    "1️⃣ Маған конспектілеріңді жібер — біреуін немесе бірнешеуін:\n"
    "   мәтін, PDF, Word (.docx) немесе дәптердің фотосы.\n"
    f"2️⃣ Бәрін жіберіп болған соң «{DONE_BUTTON}» бас.\n"
    "3️⃣ Мен тақырыпты қысқаша түсіндіремін, сосын сол түсіндірме бойынша 5 тест сұрағын беремін ✅\n\n"
    "Привет! Отправь один или несколько конспектов, потом нажми «Готово» — "
    "я коротко объясню тему и сделаю тест из 5 вопросов по объяснению."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.chat_data["materials"] = []
    await update.message.reply_text(WELCOME, reply_markup=KEYBOARD)


async def clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.chat_data["materials"] = []
    await update.message.reply_text(
        "Тазаланды 🗑 Жаңа конспектілерді жібере бер.", reply_markup=KEYBOARD
    )


# ---------- Конспектілерді жинау ----------

async def add_material(update: Update, context: ContextTypes.DEFAULT_TYPE, part):
    materials = context.chat_data.setdefault("materials", [])
    if len(materials) >= MAX_MATERIALS:
        await update.message.reply_text(
            f"Бір ретте {MAX_MATERIALS} конспектіден артық болмайды. «{DONE_BUTTON}» бас."
        )
        return
    materials.append(part)

    # Бірнеше фото бірге жіберілсе, хабарлама көбеймеуі үшін ескісін өшіреміз
    old_id = context.chat_data.pop("status_msg_id", None)
    if old_id:
        try:
            await context.bot.delete_message(update.effective_chat.id, old_id)
        except Exception:
            pass
    msg = await update.message.reply_text(
        f"📥 Қабылдадым: {len(materials)} конспект.\n"
        f"Тағы жібер немесе «{DONE_BUTTON}» бас.",
        reply_markup=KEYBOARD,
    )
    context.chat_data["status_msg_id"] = msg.message_id


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    if text == DONE_BUTTON:
        await process(update, context)
    elif text == CLEAR_BUTTON:
        await clear(update, context)
    else:
        await add_material(update, context, text)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    photo = update.message.photo[-1]  # ең үлкен өлшемі
    file = await photo.get_file()
    data = bytes(await file.download_as_bytearray())
    await add_material(update, context, types.Part.from_bytes(data=data, mime_type="image/jpeg"))


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    document = update.message.document
    name = (document.file_name or "").lower()
    file = await document.get_file()
    data = bytes(await file.download_as_bytearray())

    if name.endswith(".pdf"):
        part = types.Part.from_bytes(data=data, mime_type="application/pdf")
    elif name.endswith(".docx"):
        doc = docx.Document(io.BytesIO(data))
        part = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    elif name.endswith(".txt"):
        part = data.decode("utf-8", errors="ignore")
    elif (document.mime_type or "").startswith("image/"):
        part = types.Part.from_bytes(data=data, mime_type=document.mime_type)
    else:
        await update.message.reply_text(
            "Бұл файл түрін оқи алмаймын 😔 PDF, DOCX, TXT немесе фото жібер."
        )
        return
    await add_material(update, context, part)


# ---------- Негізгі логика: түсіндіру → тест ----------

async def process(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    materials = context.chat_data.get("materials", [])
    if not materials:
        await update.message.reply_text("Алдымен конспект жібер 📄", reply_markup=KEYBOARD)
        return

    context.chat_data["materials"] = []
    context.chat_data.pop("status_msg_id", None)
    status = await update.message.reply_text(
        f"📖 {len(materials)} конспектіні оқып жатырмын, біраз күте тұр..."
    )
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)

    # 1-қадам: түсіндірме
    try:
        explanation = await ask_gemini(materials, EXPLAIN_PROMPT, Explanation)
    except Exception:
        log.exception("Gemini error (explain)")
        await status.edit_text("Қате шықты 😔 Конспектілерді қайта жіберіп көр.")
        return

    if explanation is None or not explanation.is_study_material:
        await status.edit_text(
            "Бұл конспектіге ұқсамайды 🤔 Оқу материалын жібер: мәтін, PDF, DOCX немесе фото."
        )
        return

    points = "\n".join(f"• {p}" for p in explanation.key_points)
    explanation_text = (
        f"📌 Тақырып: {explanation.topic}\n\n"
        f"{explanation.summary}\n\n"
        f"🔑 Негізгі ұғымдар:\n{points}"
    )
    await status.edit_text(explanation_text[:4000])

    # 2-қадам: түсіндірме бойынша тест
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    try:
        quiz = await ask_gemini([explanation_text], QUIZ_PROMPT, Quiz)
    except Exception:
        log.exception("Gemini error (quiz)")
        await context.bot.send_message(chat_id, "Тест жасағанда қате шықты 😔 Қайта көріп көр.")
        return

    questions = quiz.questions[:5] if quiz else []
    if not questions:
        await context.bot.send_message(chat_id, "Тест жасай алмадым 😔 Қайта көріп көр.")
        return

    await context.bot.send_message(chat_id, f"📝 Енді өзіңді тексер: {len(questions)} сұрақ")

    quiz_id = f"{chat_id}:{update.message.message_id}"
    QUIZZES[quiz_id] = {"total": len(questions), "answered": 0, "right": 0}

    for i, q in enumerate(questions, start=1):
        options = [o[:100] for o in q.options[:4]]
        correct = min(max(q.correct_index, 0), len(options) - 1)
        message = await context.bot.send_poll(
            chat_id=chat_id,
            question=f"{i}. {q.question}"[:300],
            options=options,
            type=PollType.QUIZ,
            correct_option_id=correct,
            explanation=q.explanation[:200],
            is_anonymous=False,  # жауапты көріп, ұпай санау үшін
        )
        POLLS[message.poll.id] = {"chat_id": chat_id, "correct": correct, "quiz_id": quiz_id}


async def handle_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    answer = update.poll_answer
    info = POLLS.pop(answer.poll_id, None)
    if info is None or not answer.option_ids:
        return

    quiz = QUIZZES[info["quiz_id"]]
    quiz["answered"] += 1
    if answer.option_ids[0] == info["correct"]:
        quiz["right"] += 1

    if quiz["answered"] == quiz["total"]:
        right, total = quiz["right"], quiz["total"]
        if right == total:
            comment = "Керемет! Сен емтиханға дайынсың 🏆"
        elif right >= total - 2:
            comment = "Жақсы нәтиже! Қате жіберген сұрақтардың түсіндірмесін қайта оқы 💪"
        else:
            comment = "Түсіндірмені тағы бір рет оқып шық, сосын қайта тексер 📖"
        await context.bot.send_message(
            info["chat_id"],
            f"🎯 Нәтиже: {right}/{total}\n{comment}\n\nЖаңа конспектілерді жібер — жаңа тест жасаймын.",
        )
        del QUIZZES[info["quiz_id"]]


def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("done", process))
    app.add_handler(CommandHandler("clear", clear))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(PollAnswerHandler(handle_poll_answer))
    log.info("Bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
