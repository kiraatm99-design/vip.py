import logging
import os
import json
from datetime import datetime
from groq import Groq
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatMember
from telegram.ext import (ApplicationBuilder, CommandHandler, MessageHandler,
                           CallbackQueryHandler, filters, ContextTypes)
from flask import Flask
from threading import Thread

# ============================================================
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
GROQ_API_KEY   = os.environ.get("GROQ_API_KEY")
CHANNEL        = "@dasi_bet"
ADMIN_ID       = 7046072164
FREE_LIMIT     = 3          # توقعات مجانية يومياً
VIP_PRICE      = 5          # سعر الاشتراك بالدولار
DB_FILE        = "users.json"
# ============================================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
groq_client = Groq(api_key=GROQ_API_KEY)

# ======= Flask Keep-Alive =======
flask_app = Flask(__name__)

@flask_app.route('/')
def home():
    return "✅ Bot is running!", 200

def keep_alive():
    Thread(target=lambda: flask_app.run(host='0.0.0.0', port=8080), daemon=True).start()

# ======= Database =======
def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, 'r') as f:
            return json.load(f)
    return {"users": {}, "total_requests": 0}

def save_db(db):
    with open(DB_FILE, 'w') as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

def get_user(db, user_id, update=None):
    uid = str(user_id)
    if uid not in db["users"]:
        db["users"][uid] = {
            "name": update.effective_user.full_name if update else "",
            "username": update.effective_user.username if update else "",
            "joined": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "requests_today": 0,
            "last_request_date": "",
            "total_requests": 0,
            "vip": False,
            "vip_expiry": "",
            "blocked": False,
            "language": "ar",
            "history": [],
            "ratings": []
        }
        save_db(db)
    return db["users"][uid]

def is_vip(db, user_id):
    if user_id == ADMIN_ID:
        return True
    user = get_user(db, user_id)
    if not user["vip"]:
        return False
    if user["vip_expiry"] and datetime.now().strftime("%Y-%m-%d") > user["vip_expiry"]:
        user["vip"] = False
        save_db(db)
        return False
    return True

def check_daily_limit(db, user_id):
    if user_id == ADMIN_ID or is_vip(db, user_id):
        return True
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if user["last_request_date"] != today:
        user["requests_today"] = 0
        user["last_request_date"] = today
        save_db(db)
    return user["requests_today"] < FREE_LIMIT

def remaining_requests(db, user_id):
    if user_id == ADMIN_ID or is_vip(db, user_id):
        return "غير محدود ♾️"
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if user["last_request_date"] != today:
        return FREE_LIMIT
    return max(0, FREE_LIMIT - user["requests_today"])

def increment_requests(db, user_id, match):
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if user["last_request_date"] != today:
        user["requests_today"] = 0
        user["last_request_date"] = today
    user["requests_today"] += 1
    user["total_requests"] += 1
    db["total_requests"] += 1
    user["history"].append({"match": match, "date": datetime.now().strftime("%Y-%m-%d %H:%M")})
    if len(user["history"]) > 20:
        user["history"] = user["history"][-20:]
    save_db(db)

def is_arabic(text):
    return sum(1 for c in text if '\u0600' <= c <= '\u06FF') > len(text) * 0.2

# ======= Keyboards =======
def subscribe_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 اشترك في القناة", url=f"https://t.me/{CHANNEL[1:]}")],
        [InlineKeyboardButton("✅ تحقق من الاشتراك", callback_data="check_sub")]
    ])

def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚽ توقع مباراة", callback_data="predict"),
         InlineKeyboardButton("🎫 قسيمة VIP", callback_data="coupon")],
        [InlineKeyboardButton("📜 سجل توقعاتي", callback_data="history"),
         InlineKeyboardButton("💎 اشتراك VIP", callback_data="vip_info")],
        [InlineKeyboardButton("📊 إحصائياتي", callback_data="my_stats")]
    ])

def vip_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 اشترك الآن - $5/شهر", callback_data="pay_vip")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]
    ])

def rating_keyboard(match_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⭐", callback_data=f"rate_1_{match_id}"),
         InlineKeyboardButton("⭐⭐", callback_data=f"rate_2_{match_id}"),
         InlineKeyboardButton("⭐⭐⭐", callback_data=f"rate_3_{match_id}"),
         InlineKeyboardButton("⭐⭐⭐⭐", callback_data=f"rate_4_{match_id}"),
         InlineKeyboardButton("⭐⭐⭐⭐⭐", callback_data=f"rate_5_{match_id}")]
    ])

# ======= System Prompts =======
ANALYSIS_PROMPT = """أنت محلل كرة قدم محترف على مستوى عالمي. تحلل المباريات بعمق وتقدم توقعات دقيقة.

قاعدة اللغة: رد بنفس لغة المستخدم (عربي أو إنجليزي).

عند تحليل مباراة قدم التقرير التالي بشكل احترافي:

━━━━━━━━━━━━━━━━━━━━━
🏟️ **[اسم الفريق الأول] ⚔️ [اسم الفريق الثاني]**
📅 التحليل: [التاريخ]
━━━━━━━━━━━━━━━━━━━━━

📊 **تحليل الشكل الأخير:**
• [الفريق الأول]: آخر 5 مباريات + الأداء العام
• [الفريق الثاني]: آخر 5 مباريات + الأداء العام

⚖️ **مقارنة القوى:**
• الهجوم | الدفاع | الوسط | المعنويات

🏆 **التوقع النهائي:**
• الفائز المرجح: [الفريق] بنسبة [X]%
• التعادل: [X]%
• فوز الزائر: [X]%

⚽ **توقع النتيجة الأرجح:** [X - X]
💰 **الأود المقدر:** [X.XX]

🎯 **أسواق الرهان:**
• 1X2: [التوصية + الأود]
• كلا الفريقين يسجلان: [نعم/لا + الأود]
• أوفر/أندر 2.5: [التوصية + الأود]
• أوفر/أندر 1.5: [التوصية + الأود]

🟨 **توقعات البطاقات:**
• بطاقات صفراء: أوفر/أندر [X] | الأود: [X.XX]
• أكثر لاعب عرضة للبطاقة: [الاسم]

🔄 **توقعات الركنيات:**
• ركنيات: أوفر/أندر [X] | الأود: [X.XX]
• الفريق الأكثر ركنيات: [الفريق]

⚠️ **عوامل مهمة:**
• الغيابات والإصابات
• الضغط النفسي والمعنويات
• عامل الملعب (هجوم/دفاع)
• الطقس والظروف

📈 **نسبة الثقة بالتوقع:** [X]%
━━━━━━━━━━━━━━━━━━━━━
⚠️ للترفيه فقط | الرهان على مسؤوليتك"""

COUPON_PROMPT = """أنت محلل كرة قدم محترف. اختر أفضل 4 مباريات من القائمة وضعها في قسيمة واحدة.

لكل مباراة اختر التوقع الأكثر أماناً (أود منخفض وثقة عالية).

قدم القسيمة بهذا الشكل:

🎫 **القسيمة الذهبية**
━━━━━━━━━━━━━━━━━━━━━
[رقم]. [الفريق1 vs الفريق2]
   ✅ التوقع: [التوقع]
   💰 الأود: [X.XX]
   📊 الثقة: [X]%

[كرر لـ 4 مباريات]
━━━━━━━━━━━━━━━━━━━━━
💰 **الأود الإجمالي:** [X.XX]
📊 **نسبة النجاح المتوقعة:** [X]%
💡 **الرهان المقترح:** وحدة واحدة فقط
━━━━━━━━━━━━━━━━━━━━━
⚠️ للترفيه فقط"""

# ======= Handlers =======
async def is_subscribed(user_id, context):
    if user_id == ADMIN_ID:
        return True
    try:
        member = await context.bot.get_chat_member(CHANNEL, user_id)
        return member.status in [ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER]
    except:
        return False

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    user_id = update.effective_user.id
    get_user(db, user_id, update)

    if not await is_subscribed(user_id, context):
        await update.message.reply_text(
            "⛔ *يجب الاشتراك في قناتنا أولاً!*\n\n"
            f"📢 {CHANNEL}\n\n"
            "اشترك ثم اضغط تحقق ✅",
            parse_mode="Markdown",
            reply_markup=subscribe_keyboard()
        )
        return

    vip_status = "💎 VIP" if is_vip(db, user_id) else "🆓 مجاني"
    remaining = remaining_requests(db, user_id)

    await update.message.reply_text(
        f"🤖 *بوت توقعات المباريات الاحترافي*\n\n"
        f"👤 مرحباً {update.effective_user.first_name}!\n"
        f"🏷️ حسابك: {vip_status}\n"
        f"🎯 توقعات متبقية اليوم: *{remaining}*\n\n"
        f"اختر ما تريد 👇",
        parse_mode="Markdown",
        reply_markup=main_keyboard()
    )

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    db = load_db()
    user_id = query.from_user.id
    data = query.data

    if data == "check_sub":
        if await is_subscribed(user_id, context):
            await query.edit_message_text(
                "✅ *تم التحقق! أهلاً بك!*\n\nاضغط /start للبدء",
                parse_mode="Markdown"
            )
        else:
            await query.edit_message_text(
                f"❌ لم تشترك بعد!\n\nاشترك في {CHANNEL} أولاً.",
                reply_markup=subscribe_keyboard()
            )

    elif data == "predict":
        await query.edit_message_text(
            "⚽ *أرسل اسم المباراة*\n\nمثال: ريال مدريد vs برشلونة",
            parse_mode="Markdown"
        )

    elif data == "coupon":
        if not is_vip(db, user_id):
            await query.edit_message_text(
                "🔒 *القسيمة الذهبية للمشتركين VIP فقط!*\n\n"
                "اشترك بـ $5/شهر للحصول على:\n"
                "✅ قسيمة 4 مباريات يومياً\n"
                "✅ توقعات غير محدودة\n"
                "✅ تحليل احترافي متقدم",
                parse_mode="Markdown",
                reply_markup=vip_keyboard()
            )
        else:
            await query.edit_message_text(
                "🎫 *القسيمة الذهبية*\n\n"
                "أرسل 4 مباريات أو أكثر وسأختار أفضلها!\n\n"
                "مثال:\n"
                "ريال مدريد vs برشلونة\n"
                "ليفربول vs مانشستر سيتي\n"
                "باريس vs بايرن\n"
                "يوفنتوس vs ميلان",
                parse_mode="Markdown"
            )
            context.user_data["mode"] = "coupon"

    elif data == "vip_info":
        await query.edit_message_text(
            "💎 *اشتراك VIP - $5 شهرياً*\n\n"
            "المزايا:\n"
            "✅ توقعات غير محدودة\n"
            "✅ القسيمة الذهبية (4 مباريات)\n"
            "✅ تحليل متقدم بالأودد\n"
            "✅ توقعات الركنيات والبطاقات\n"
            "✅ أولوية في الرد\n\n"
            "للاشتراك تواصل مع المشرف.",
            parse_mode="Markdown",
            reply_markup=vip_keyboard()
        )

    elif data == "pay_vip":
        await query.edit_message_text(
            "💳 *للاشتراك VIP:*\n\n"
            "تواصل مع المشرف مباشرة:\n"
            "👤 @Admin\n\n"
            "السعر: $5 / شهر\n"
            "يتم التفعيل خلال دقائق ✅",
            parse_mode="Markdown"
        )

    elif data == "history":
        user = get_user(db, user_id, query)
        history = user.get("history", [])
        if not history:
            await query.edit_message_text("📜 لا يوجد سجل توقعات بعد!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]]))
        else:
            text = "📜 *آخر توقعاتك:*\n\n"
            for i, h in enumerate(reversed(history[-10:]), 1):
                text += f"{i}. ⚽ {h['match']}\n   📅 {h['date']}\n\n"
            await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]]))

    elif data == "my_stats":
        user = get_user(db, user_id, query)
        vip_status = "💎 VIP نشط" if is_vip(db, user_id) else "🆓 مجاني"
        remaining = remaining_requests(db, user_id)
        await query.edit_message_text(
            f"📊 *إحصائياتك:*\n\n"
            f"👤 الاسم: {user['name']}\n"
            f"🏷️ النوع: {vip_status}\n"
            f"🎯 توقعات اليوم المتبقية: {remaining}\n"
            f"📈 إجمالي طلباتك: {user['total_requests']}\n"
            f"📅 تاريخ الانضمام: {user['joined']}",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]])
        )

    elif data == "back_main":
        vip_status = "💎 VIP" if is_vip(db, user_id) else "🆓 مجاني"
        remaining = remaining_requests(db, user_id)
        await query.edit_message_text(
            f"🤖 *بوت توقعات المباريات*\n\n"
            f"🏷️ حسابك: {vip_status}\n"
            f"🎯 توقعات متبقية اليوم: *{remaining}*\n\n"
            f"اختر ما تريد 👇",
            parse_mode="Markdown",
            reply_markup=main_keyboard()
        )

    elif data.startswith("rate_"):
        parts = data.split("_")
        stars = int(parts[1])
        user = get_user(db, user_id, query)
        user["ratings"].append({"stars": stars, "date": datetime.now().strftime("%Y-%m-%d")})
        save_db(db)
        await query.edit_message_text(f"{'⭐' * stars} شكراً على تقييمك!")

async def analyze_match(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    user_id = update.effective_user.id
    user_message = update.message.text.strip()
    arabic = is_arabic(user_message)

    if not await is_subscribed(user_id, context):
        await update.message.reply_text(
            f"⛔ يجب الاشتراك في {CHANNEL} أولاً!",
            reply_markup=subscribe_keyboard()
        )
        return

    user = get_user(db, user_id, update)
    if user.get("blocked"):
        await update.message.reply_text("⛔ تم حظرك من استخدام البوت.")
        return

    # وضع القسيمة
    if context.user_data.get("mode") == "coupon":
        context.user_data["mode"] = None
        wait = await update.message.reply_text("🎫 جاري بناء القسيمة الذهبية... ⏳")
        try:
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                max_tokens=2000,
                messages=[
                    {"role": "system", "content": COUPON_PROMPT},
                    {"role": "user", "content": f"هذه المباريات:\n{user_message}"}
                ]
            )
            result = response.choices[0].message.content
            await wait.delete()
            await update.message.reply_text(result, parse_mode="Markdown")
        except Exception as e:
            logger.error(e)
            await wait.edit_text("❌ حدث خطأ، حاول مرة أخرى.")
        return

    # تحقق من الحد اليومي
    if not check_daily_limit(db, user_id):
        remaining = remaining_requests(db, user_id)
        await update.message.reply_text(
            "⛔ *انتهت توقعاتك المجانية اليوم!*\n\n"
            f"الحد اليومي: {FREE_LIMIT} توقعات مجاناً\n\n"
            "💎 *اشترك VIP بـ $5/شهر للحصول على:*\n"
            "✅ توقعات غير محدودة\n"
            "✅ القسيمة الذهبية\n"
            "✅ تحليل متقدم\n\n"
            "اضغط /start للاشتراك",
            parse_mode="Markdown"
        )
        return

    wait = await update.message.reply_text(
        "🔍 جاري تحليل المباراة بعمق..." if arabic else "🔍 Analyzing match in depth..."
    )

    try:
        response = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=2000,
            messages=[
                {"role": "system", "content": ANALYSIS_PROMPT},
                {"role": "user", "content": f"حلل هذه المباراة: {user_message}"}
            ]
        )
        result = response.choices[0].message.content
        increment_requests(db, user_id, user_message)
        remaining = remaining_requests(db, user_id)

        await wait.delete()
        await update.message.reply_text(result, parse_mode="Markdown")
        await update.message.reply_text(
            f"🎯 توقعاتك المتبقية اليوم: *{remaining}*",
            parse_mode="Markdown",
            reply_markup=rating_keyboard(hash(user_message) % 10000)
        )
    except Exception as e:
        logger.error(e)
        try:
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                max_tokens=2000,
                messages=[
                    {"role": "system", "content": ANALYSIS_PROMPT},
                    {"role": "user", "content": f"حلل هذه المباراة: {user_message}"}
                ]
            )
            result = response.choices[0].message.content
            increment_requests(db, user_id, user_message)
            await wait.delete()
            await update.message.reply_text(result)
        except:
            await wait.edit_text("❌ حدث خطأ، حاول مرة أخرى.")

# ======= Admin Commands =======
async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    total_users = len(db["users"])
    vip_users = sum(1 for u in db["users"].values() if u.get("vip"))
    blocked = sum(1 for u in db["users"].values() if u.get("blocked"))
    total_req = db.get("total_requests", 0)

    await update.message.reply_text(
        f"👑 *لوحة التحكم*\n\n"
        f"👥 إجمالي المستخدمين: {total_users}\n"
        f"💎 مشتركو VIP: {vip_users}\n"
        f"⛔ المحظورون: {blocked}\n"
        f"📊 إجمالي الطلبات: {total_req}\n\n"
        f"*الأوامر:*\n"
        f"/vip [ID] - تفعيل VIP\n"
        f"/unvip [ID] - إلغاء VIP\n"
        f"/ban [ID] - حظر مستخدم\n"
        f"/unban [ID] - فك الحظر\n"
        f"/broadcast [رسالة] - رسالة جماعية\n"
        f"/users - قائمة المستخدمين",
        parse_mode="Markdown"
    )

async def vip_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("استخدام: /vip [ID المستخدم]")
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["vip"] = True
        from datetime import timedelta
        expiry = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        db["users"][uid]["vip_expiry"] = expiry
        save_db(db)
        await update.message.reply_text(f"✅ تم تفعيل VIP للمستخدم {uid} حتى {expiry}")
        try:
            await context.bot.send_message(int(uid), "🎉 *تم تفعيل اشتراك VIP الخاص بك!*\n\nاستمتع بتوقعات غير محدودة والقسيمة الذهبية ✅", parse_mode="Markdown")
        except:
            pass
    else:
        await update.message.reply_text("❌ المستخدم غير موجود")

async def unvip_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["vip"] = False
        save_db(db)
        await update.message.reply_text(f"✅ تم إلغاء VIP للمستخدم {uid}")

async def ban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["blocked"] = True
        save_db(db)
        await update.message.reply_text(f"⛔ تم حظر المستخدم {uid}")

async def unban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["blocked"] = False
        save_db(db)
        await update.message.reply_text(f"✅ تم فك حظر المستخدم {uid}")

async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("استخدام: /broadcast [الرسالة]")
        return
    db = load_db()
    msg = " ".join(context.args)
    sent, failed = 0, 0
    for uid in db["users"]:
        try:
            await context.bot.send_message(int(uid), f"📢 *رسالة من الإدارة:*\n\n{msg}", parse_mode="Markdown")
            sent += 1
        except:
            failed += 1
    await update.message.reply_text(f"✅ أُرسلت لـ {sent} مستخدم\n❌ فشل: {failed}")

async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    text = "👥 *قائمة المستخدمين:*\n\n"
    for uid, u in list(db["users"].items())[:20]:
        vip = "💎" if u.get("vip") else "🆓"
        blocked = "⛔" if u.get("blocked") else ""
        text += f"{vip}{blocked} {u.get('name','?')} | ID: {uid} | طلبات: {u.get('total_requests',0)}\n"
    await update.message.reply_text(text, parse_mode="Markdown")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    total = len(db["users"])
    vip = sum(1 for u in db["users"].values() if u.get("vip"))
    req = db.get("total_requests", 0)
    today = datetime.now().strftime("%Y-%m-%d")
    today_users = sum(1 for u in db["users"].values() if u.get("last_request_date") == today)
    await update.message.reply_text(
        f"📊 *إحصائيات البوت:*\n\n"
        f"👥 المستخدمون: {total}\n"
        f"💎 VIP: {vip}\n"
        f"📈 الطلبات الإجمالية: {req}\n"
        f"🟢 نشطون اليوم: {today_users}",
        parse_mode="Markdown"
    )

# ======= Main =======
def main():
    keep_alive()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin))
    app.add_handler(CommandHandler("vip", vip_command))
    app.add_handler(CommandHandler("unvip", unvip_command))
    app.add_handler(CommandHandler("ban", ban_command))
    app.add_handler(CommandHandler("unban", unban_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("users", users_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, analyze_match))

    logger.info("✅ البوت يعمل!")
    app.run_polling()

if __name__ == "__main__":
    main()
