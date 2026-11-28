"""
BOT.PY - Kafil / Garant (Escrow Middleman) Telegram Boti
Aiogram 3.x asosida to'liq, xatosiz, modulli arxitektura va TolovAPI rasmiy integratsiyasi.
"""
import os
import sys
import re
import json
import random
import string
import logging
import asyncio
import time
import requests
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Tuple

from aiohttp import web, ClientSession, ClientTimeout
from aiogram import Bot, Dispatcher, Router, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    BufferedInputFile,
    ChatMemberUpdated,
    TelegramObject
)

from config import (
    BOT_TOKEN, ADMIN_IDS, DEFAULT_CARD_NUMBER, DEFAULT_CARD_OWNER,
    TOLOV_API_URL, SHOP_ID, SHOP_KEY, PORT, TZ, esc_html, fmt, is_admin, format_card
)
import database as db
from ai_helper import (
    ask_gemini_ai,
    check_chat_safety,
    analyze_deals_for_admin,
    validate_user_input,
    ai_chat_guardian,
    verify_statement_with_ai,
    verify_statement_with_ai_async,
    ai_dispute_solver,
    calculate_payout_details
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)
logger = logging.getLogger("kafil_bot")

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ============================ MAJBURIY OBUNA MIDDLEWARE ============================
class MandatorySubMiddleware(BaseMiddleware):
    """
    Kanalga a'zo bo'lmagan foydalanuvchilar uchun botni to'liq bloklovchi middleware.
    Faqat barcha majburiy kanallarga a'zo bo'lgandagina bot ishlaydi.
    """
    async def __call__(
        self,
        handler: Any,
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user = data.get("event_from_user")
        if not user:
            return await handler(event, data)

        uid = user.id

        # Admin panel boshqaruvi va test uchun adminga to'liq ruxsat berish
        if is_admin(uid):
            return await handler(event, data)

        # check_sub callbackiga ruxsat berish
        if isinstance(event, CallbackQuery) and event.data == "check_sub":
            return await handler(event, data)

        # Guruhdagi xabarlarni bloklamaymiz (faqat bot shaxsiy chati bloklanadi)
        chat = data.get("event_chat")
        if chat and chat.type in ("group", "supergroup"):
            return await handler(event, data)

        # Obunani tekshirish
        is_sub, missing = await check_user_subscribed(uid)
        if not is_sub:
            kb = []
            for ch in missing:
                kb.append([InlineKeyboardButton(text=f"📢 {ch['channel_title']}", url=ch["invite_link"])])
            kb.append([InlineKeyboardButton(text="✅ Obunani tekshirish", callback_data="check_sub")])

            text = (
                f"⚠️ <b>DIQQAT: Botdan foydalanish uchun rasmiy kanallarga a'zo bo'ling!</b>\n\n"
                f"Kafil botining barcha xizmatlari va kafolatli savdolardan to'liq foydalanish uchun quyidagi kanallarga obuna bo'lishingiz shart:\n\n"
                f"<i>(A'zo bo'lgach, «✅ Obunani tekshirish» tugmasini bosing)</i>"
            )

            if isinstance(event, Message):
                await event.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
            elif isinstance(event, CallbackQuery):
                await event.answer("⚠️ Avval barcha kanallarga a'zo bo'ling!", show_alert=True)
                try:
                    await event.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
                except Exception:
                    pass
            return

        return await handler(event, data)

dp.message.middleware(MandatorySubMiddleware())
dp.callback_query.middleware(MandatorySubMiddleware())

router = Router()
dp.include_router(router)

# ============================ 1. UNIKAL KOD GENERATORLARI ============================
def generate_deal_id() -> str:
    chars = string.ascii_uppercase + string.digits
    for _ in range(20):
        code = "K" + "".join(random.choice(chars) for _ in range(6))
        exists = db.get_deal(code)
        if not exists:
            return code
    return "K" + str(random.randint(100000, 999999))

def generate_group_code() -> str:
    return "KAFIL-" + "".join(random.choice("0123456789ABCDEF") for _ in range(5))

# ============================ 2. ASOSIY MENYU TUGMALARI ============================
def main_menu_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="📜 𝗧𝗮𝗿𝗶𝘅"), KeyboardButton(text="🆘 𝗦𝗢𝗦 (𝗬𝗼𝗿𝗱𝗮𝗺)")],
        [KeyboardButton(text="👥 𝗥𝗲𝗳𝗲𝗿𝗮𝗹 𝗧𝗶𝘇𝗶𝗺𝗶"), KeyboardButton(text="🤝 𝗬𝗮𝗻𝗴𝗶 𝗦𝗮𝘃𝗱𝗼 𝗢𝗰𝗵𝗶𝘀𝗵")],
        [KeyboardButton(text="🚫 𝗙𝗶𝗿𝗶𝗯𝗴𝗮𝗿𝗹𝗮𝗿 𝗥𝗼'𝘆𝘅𝗮𝘁𝗶"), KeyboardButton(text="💾 𝗭𝗮𝘅𝗶𝗿𝗮 𝗡𝘂𝘀𝘅𝗮 (𝗕𝗮𝗰𝗸𝘂𝗽)")],
        [KeyboardButton(text="📑 𝗔𝗿𝗶𝘇𝗮𝗹𝗮𝗿𝗶𝗺"), KeyboardButton(text="📊 𝗜𝘀𝗯𝗼𝘁𝗹𝗮𝗿")]
    ]
    # Faqat va faqat haqiqiy bot adminlariga alohida qatorda Admin Panel tugmasi ko'rsatiladi
    if is_admin(user_id):
        kb.append([KeyboardButton(text="🌟 𝗔𝗱𝗺𝗶𝗻 𝗣𝗮𝗻𝗲𝗹")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

# ============================ 3. FSM HOLATLARI ============================
class CreateDealFSM(StatesGroup):
    mode = State()
    title = State()
    seller = State()
    amount = State()
    fee_payer = State()
    group_link = State()

class SOSFSM(StatesGroup):
    ai_query = State()
    complaint_seller = State()
    complaint_reason = State()
    deal_complaint_reason = State()

class WithdrawFSM(StatesGroup):
    amount = State()
    anketa = State()
    card_number = State()
    card_owner = State()

class ConnectChannelFSM(StatesGroup):
    channel_link = State()

class BackupFSM(StatesGroup):
    upload_file = State()

class AdminFSM(StatesGroup):
    broadcast = State()
    broadcast_channels = State()
    add_black_user = State()
    add_black_reason = State()
    add_channel_id = State()
    add_channel_title = State()
    add_channel_link = State()
    change_card = State()
    change_owner = State()
    change_commission = State()
    change_admin_user = State()
    change_proofs_channel = State()
    change_ad_photo = State()
    change_ref_reward = State()
    ai_chat = State()
    reply_ticket_id = State()
    reply_ticket_text = State()
    upload_full_backup = State()
    change_custom_emoji = State()
    set_custom_emoji_slot = State()

# ============================ 3b. QIMIRLAYDIGAN EMOJI VA AQLLI KOMISSIYA ============================
EMOJI_SLOTS = {
    "🛡": "Kafolat / Bosh menyu",
    "🤝": "Yangi savdo / Bitim",
    "💳": "To'lov / Karta",
    "✅": "Tasdiqlash / Muvaffaqiyat",
    "⚠️": "Ogohlantirish / Diqqat",
    "🚨": "Shikoyat / Firibgar",
    "👥": "Referal / Do'stlar",
    "💸": "Pul yechish / Balans",
    "📜": "Tarix / Loglar",
    "🆘": "SOS / Yordam",
    "👑": "Admin Panel",
    "🎁": "Sovg'a / Bonus",
    "📦": "Mahsulot / Tovar"
}

_EMOJI_CACHE: Dict[str, str] = {}

def clear_emoji_cache():
    """Emoji keshini tozalash (sozlamalar o'zgarganda darhol yangilanishi uchun)."""
    _EMOJI_CACHE.clear()

def E(default_emoji: str) -> str:
    """Ikonkani dinamik Custom Telegram Emojiga almashtiruvchi markaziy funksiya."""
    if default_emoji in _EMOJI_CACHE:
        return _EMOJI_CACHE[default_emoji]
    cid = db.get_setting(f"custom_emoji_{default_emoji}", "")
    if cid and str(cid).strip():
        clean_cid = str(cid).strip()
        rendered = f'<tg-emoji emoji-id="{clean_cid}">{default_emoji}</tg-emoji>'
    else:
        rendered = default_emoji
    _EMOJI_CACHE[default_emoji] = rendered
    return rendered

render_emoji = E

def get_custom_emoji(setting_key: str = "custom_anim_emoji", default_id: str = "6046154264353442824", fallback: str = "🌟") -> str:
    """Telegram Custom (qimirlaydigan) emojini dinamik HTML formatda qaytaradi."""
    eid = db.get_setting(setting_key, default_id)
    fb = db.get_setting(f"{setting_key}_fb", fallback)
    if eid and eid.strip():
        clean_id = eid.strip()
        if "<tg-emoji" in clean_id:
            return clean_id
        return f'<tg-emoji emoji-id="{clean_id}">{fb}</tg-emoji>'
    return fb

def calculate_fee_for_user(amount: int, completed_deals: int) -> Tuple[int, int, str]:
    """
    (fee_pct, fee, badge_text) qaytaradi.
    1-savdo: 0% (MUTLAQO BEPUL!)
    Pog'onali:
      1 000 – 50 000: 5%
      50 001 – 300 000: 4%
      > 300 000: 3%
    """
    if completed_deals == 0:
        return 0, 0, "🎁 <b>1-savdongiz uchun komissiya: 0% (MUTLAQO BEPUL!)</b>"

    comm_mode = db.get_setting("commission_mode", "tiered")
    if comm_mode == "fixed":
        pct = int(db.get_setting("commission_percent", "5"))
        fee = int(amount * pct / 100)
        return pct, fee, f"💼 <b>Qat'iy komissiya: {pct}%</b>"

    if amount <= 50000:
        pct = 5
    elif amount <= 300000:
        pct = 4
    else:
        pct = 3
    fee = int(amount * pct / 100)
    return pct, fee, f"📊 <b>Pog'onali komissiya ({fmt(amount)} so'm uchun): {pct}%</b>"

# ============================ 4. TOLOVAPI.UZ INTEGRATSIYASI ============================
_active_checking_deals = set()

def tolovapi_sync_request(path: str, params: dict, method: str = "POST", timeout: int = 15) -> dict:
    """TolovAPI.uz rasmiy API mijozi (X-Shop-Key sarlavhasi bilan)."""
    url = f"{TOLOV_API_URL.rstrip('/')}/{path.lstrip('/')}"
    full_params = {"shop_id": str(SHOP_ID), **params}
    headers = {"X-Shop-Key": str(SHOP_KEY)}
    try:
        if method.upper() == "GET":
            r = requests.get(url, params=full_params, headers=headers, timeout=timeout)
        else:
            r = requests.post(url, json=full_params, headers=headers, timeout=timeout)
        return r.json()
    except Exception as exc:
        logger.error(f"TolovAPI xatosi ({path}): {exc}")
        return {"ok": False, "error": str(exc)}

async def tolovapi_request(path: str, params: dict, method: str = "POST", timeout_sec: int = 15) -> dict:
    return await asyncio.to_thread(tolovapi_sync_request, path, params, method, timeout_sec)

async def create_payment_async(amount: int, order_id: Optional[str] = None, user_id: Optional[int] = None) -> Optional[dict]:
    """TolovAPI orqali yangi to'lov hisobini ochish."""
    oid = str(order_id) if order_id else f"ORD{random.randint(100000, 999999)}"
    res = await tolovapi_request("payment/create", {"amount": int(amount), "order_id": oid}, method="POST", timeout_sec=15)

    if res.get("error_code") == "amount_busy" or res.get("error") == "amount_busy":
        suggested = res.get("suggested_amount")
        if suggested and int(suggested) != amount:
            logger.info(f"TolovAPI: {amount} summa band, taklif: {suggested} bilan ochilmoqda...")
            res = await tolovapi_request("payment/create", {"amount": int(suggested), "order_id": oid}, method="POST", timeout_sec=15)

    if res.get("ok") or res.get("payment_id"):
        return {
            "ok": True,
            "payment_id": str(res.get("payment_id", "")),
            "amount": int(res.get("amount", amount)),
            "card_number": res.get("card_number") or db.get_setting("card_number", DEFAULT_CARD_NUMBER),
            "card_owner": DEFAULT_CARD_OWNER,
            "expires_in": res.get("expires_in", 300),
            "payment_url": res.get("payment_url", ""),
            "raw": res
        }
    logger.warning(f"TolovAPI create muvaffaqiyatsiz bo'ldi: {res}")
    return None

async def check_payment_status_async(payment_id: str) -> Optional[dict]:
    """TolovAPI orqali to'lov holatini tekshirish (GET orqali)."""
    if not payment_id:
        return None
    res = await tolovapi_request("payment/status", {"payment_id": str(payment_id)}, method="GET", timeout_sec=10)
    st = str(res.get("status", "")).lower()
    return {
        "ok": res.get("ok", False) or (st in ("paid", "pending", "success")),
        "paid": (st in ("paid", "success")),
        "status": st,
        "amount": res.get("amount"),
        "card_number": res.get("card_number"),
        "raw": res
    }

async def cancel_payment_async(payment_id: str) -> bool:
    """TolovAPI orqali to'lovni bekor qilish."""
    if not payment_id:
        return False
    res = await tolovapi_request("payment/cancel", {"payment_id": str(payment_id)}, method="POST")
    return res.get("ok", False) or res.get("status") == "cancel"

# ============================ 5. MAJBURIY OBUNA VA REFERALLAR ============================
async def check_user_subscribed(user_id: int) -> Tuple[bool, List[dict]]:
    channels = db.q("SELECT * FROM mandatory_channels")
    if not channels:
        return True, []
    unsubscribed = []
    for ch in channels:
        try:
            raw_cid = str(ch["channel_id"]).strip()
            if "t.me/" in raw_cid:
                clean_un = raw_cid.split("t.me/")[-1].split("/")[0].split("?")[0].lstrip("@")
                cid = f"@{clean_un}"
            elif raw_cid.lstrip("-").isdigit():
                cid = int(raw_cid)
            else:
                cid = raw_cid if raw_cid.startswith("@") else f"@{raw_cid}"
            member = await bot.get_chat_member(chat_id=cid, user_id=user_id)
            if member.status in ("creator", "administrator", "member", "restricted"):
                continue
            else:
                unsubscribed.append(dict(ch))
        except Exception as e:
            # Agar foydalanuvchi kanalda bo'lmasa yoki Telegram xatolik qaytarsa:
            logger.warning(f"Kanalga a'zolikni tekshirish xatosi (user={user_id}, ch={ch.get('channel_title')}): {e}")
            unsubscribed.append(dict(ch))
    return (len(unsubscribed) == 0), unsubscribed

async def reward_referral_if_eligible(referred_id: int):
    try:
        # 1. Foydalanuvchi majburiy kanallarga a'zo bo'lganini qat'iy tekshirish
        is_sub, _ = await check_user_subscribed(referred_id)
        if not is_sub:
            return

        # 2. Telefon raqami tasdiqlangan bo'lishi shart
        raw_u = db.get_user(referred_id)
        if not raw_u:
            return
        u = dict(raw_u)
        if not u.get("phone_number") or not u.get("referred_by"):
            return

        raw_ref = db.q("SELECT * FROM referrals WHERE referred_id=? AND status='pending'", (referred_id,), one=True)
        if not raw_ref:
            return
        ref_row = dict(raw_ref)

        referrer_id = u["referred_by"]
        source_ch = ref_row.get("source_channel_id")

        # Agar kanaldan bo'lmasa, kunlik 20 ta limitni tekshirish
        if not source_ch:
            today_prefix = datetime.now(TZ).strftime("%Y-%m-%d")
            today_count = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND status='rewarded' AND created_at LIKE ?",
                               (referrer_id, f"{today_prefix}%"), one=True)["c"]
            if today_count >= 20:
                logger.info(f"Referrer {referrer_id} kunlik 20 ta limitga yetgan.")
                return
            extra_info = f"Bugun qo'shgan do'stlaringiz: <b>{today_count + 1}/20 ta</b>"
        else:
            extra_info = "Kanalingiz orqali yangi a'zo qo'shildi!"

        # Admin belgilagan dinamik referal mukofoti:
        ref_reward = int(db.get_setting("referral_reward_amount", "100"))

        now_s = datetime.now(TZ).isoformat()
        db.q("UPDATE users SET referral_balance=referral_balance+? WHERE user_id=?", (ref_reward, referrer_id), commit=True)
        db.q("UPDATE referrals SET status='rewarded', updated_at=? WHERE id=?", (now_s, ref_row["id"]), commit=True)

        try:
            await bot.send_message(
                referrer_id,
                f"🎉 <b>YANGI REFERAL MUKOFOTI!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Siz taklif qilgan foydalanuvchi (@{esc_html(u.get('username') or str(referred_id))}) majburiy kanallarga a'zo bo'ldi va telefonini tasdiqladi.\n"
                f"💰 Hisobingizga <b>+{fmt(ref_reward)} so'm</b> qo'shildi!\n"
                f"{extra_info}"
            )
        except Exception:
            pass
    except Exception as e:
        logger.error(f"reward_referral_if_eligible xatosi: {e}")

async def penalize_referral_if_left(user_id: int):
    ref = db.q("SELECT * FROM referrals WHERE referred_id=? AND status='rewarded'", (user_id,), one=True)
    if not ref:
        return
    referrer_id = ref["referrer_id"]
    referrer = db.get_user(referrer_id)
    if not referrer:
        return

    now_s = datetime.now(TZ).isoformat()
    new_bal = referrer["referral_balance"] - 200
    db.q("UPDATE users SET referral_balance=? WHERE user_id=?", (new_bal, referrer_id), commit=True)
    db.q("UPDATE referrals SET status='penalized', updated_at=? WHERE id=?", (now_s, ref["id"]), commit=True)

    try:
        left_u = db.get_user(user_id)
        tag = f"@{left_u['username']}" if left_u and left_u['username'] else f"ID {user_id}"
        await bot.send_message(
            referrer_id,
            f"⚠️ <b>REFERAL JARIMASI: -200 so'm!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Siz taklif qilgan {tag} kanaldan chiqib ketdi.\n"
            f"Qoidalarga muvofiq hisobingizdan <b>200 so'm</b> jarima ayirildi.\n"
            f"Joriy balansingiz: <b>{fmt(new_bal)} so'm</b>"
        )
    except Exception:
        pass

# ============================ ISBOTLAR KANALI YORDAMCHILARI ============================
def mask_card_for_proof(card_str: str) -> str:
    raw = re.sub(r"\D", "", card_str or "")
    if len(raw) == 16:
        return f"{raw[:4]} **** **** **{raw[-2:]}"
    elif len(raw) >= 4:
        return f"{raw[:4]} **** **{raw[-2:]}"
    return "**** **"

def mask_name_for_proof(name_str: str) -> str:
    parts = (name_str or "").strip().split()
    if not parts:
        return "F*******"
    masked = []
    for p in parts:
        if len(p) <= 1:
            masked.append(p + "*")
        else:
            masked.append(p[0].upper() + "*" * (len(p) - 1))
    return " ".join(masked)

def parse_withdrawal_anketa(text: str) -> Tuple[bool, str, str, str]:
    """Foydalanuvchi yuborgan karta va ism anketasini tekshirish."""
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]

    # 1. Karta raqamini qidirish:
    card_num = ""
    for l in lines:
        if any(k in l.lower() for k in ["karta", "raqam"]):
            clean_l = re.sub(r"(?i)^(1\s*[\.\):-]?\s*)?(karta\s*raqam[i]?|karta|raqam[i]?)\s*[:=-]?\s*", "", l).strip()
            digits_in_line = re.sub(r"\D", "", clean_l)
            if len(digits_in_line) == 16:
                card_num = digits_in_line
                break

    if not card_num:
        match = re.search(r"(?:(?:\b|(?<=\D)))(8600|9860|5614|6262|4\d{3}|5\d{3})(?:[\s-]*)(\d{4})(?:[\s-]*)(\d{4})(?:[\s-]*)(\d{4})(?=\D|\b)", text or "")
        if match:
            card_num = "".join(match.groups())

    if not card_num:
        match_any = re.search(r"(?:(?:\b|(?<=\D)))(\d{4})(?:[\s-]*)(\d{4})(?:[\s-]*)(\d{4})(?:[\s-]*)(\d{4})(?=\D|\b)", text or "")
        if match_any:
            card_num = "".join(match_any.groups())

    # 2. Karta egasi:
    owner = ""
    for l in lines:
        lower_l = l.lower()
        if any(k in lower_l for k in ["karta egasi", "egasi", "ism", "familiya", "nomi"]):
            clean = re.sub(r"(?i)^(2\s*[\.\):-]?\s*)?(karta\s*egasi|ism\s*familiya|egasi|ism|familiya|karta\s*nomi)\s*[:=-]?\s*", "", l).strip()
            clean_name = re.sub(r"[0-9#@_\*]", "", clean).strip()
            parts = clean_name.split()
            if len(parts) >= 2 and all(len(p) >= 2 for p in parts):
                owner = " ".join(parts[:3]).upper()
                break

    if not owner:
        for l in lines:
            if not re.search(r"\d{10,}", l):
                words = [w for w in re.findall(r"[a-zA-ZА-Яа-яЎўҚқҒғҲҳʻʼ']+", l) if w.lower() not in ["karta", "raqam", "egasi", "ism", "familiya", "id", "shablon", "anketa"]]
                if len(words) >= 2 and all(len(w) >= 2 for w in words):
                    owner = f"{words[0]} {words[1]}".upper()
                    break

    if not card_num or len(card_num) != 16:
        return False, "❌ <b>16 xonali karta raqami topilmadi yoki noto'g'ri!</b>\nIltimos, 16 xonali karta raqamingizni to'liq yozing (masalan: 8600 0000 0000 0000).", "", ""

    if not owner or len(owner.split()) < 2:
        return False, "❌ <b>Karta egasining Ism va Familiyasi to'liq yozilmadi!</b>\nIltimos, kamida 2 ta so'zdan iborat Ism va Familiyangizni to'liq kiriting (masalan: ALIYEV VALI).", "", ""

    return True, "", card_num, owner

async def post_deal_receipt_to_proofs_channel(deal: dict, now_str: str):
    cid = db.get_setting("proofs_channel_id", "")
    if not cid:
        return
    try:
        chat_id = int(cid) if str(cid).lstrip("-").isdigit() else cid
        bot_info = await bot.get_me()
        bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

        masked_card = mask_card_for_proof(deal.get("seller_card") or "")
        masked_name = mask_name_for_proof(deal.get("seller_card_owner") or "")
        amt_f = fmt(deal.get("amount", 0))
        d_id = deal.get("deal_id", "")
        title = deal.get("title", "Mahsulot")

        text = (
            f"🧾 <b>RASMIY TO'LOV CHEKI / KAFOLAT ISBOTI</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>[ ✅ TO'LOV MUVAFFAQIYATLI O'TKAZILDI ]</b>\n\n"
            f"💰 <b>To'lov summasi:</b> <b>{amt_f} so'm</b>\n"
            f"💳 <b>Qabul qiluvchi karta:</b> <code>{masked_card}</code>\n"
            f"👤 <b>Karta egasi:</b> <b>{masked_name}</b>\n"
            f"📦 <b>Savdo obyekti:</b> <b>{esc_html(title)}</b>\n"
            f"🆔 <b>Bitim raqami:</b> #{d_id}\n"
            f"📅 <b>Tasdiqlangan sana va vaqt:</b> <code>{now_str}</code>\n"
            f"🤖 <b>Kafillik xizmati:</b> {bot_un}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡 <i>Garant Admini kelishilgan mablag'ni sotuvchiga to'liq o'tkazib berdi. Savdo 100% xavfsiz yakunlandi!</i>"
        )
        await bot.send_message(chat_id, text)
    except Exception as e:
        logger.warning(f"Isbotlar kanaliga chek yuborishda xato: {e}")

async def post_blacklist_to_proofs_channel(user_id: Optional[int], username: Optional[str], reason: str):
    cid = db.get_setting("proofs_channel_id", "")
    if not cid:
        return
    try:
        chat_id = int(cid) if str(cid).lstrip("-").isdigit() else cid
        now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
        bot_info = await bot.get_me()
        bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

        u_tag = f"@{username.lstrip('@')}" if username else "Mavjud emas"
        id_str = str(user_id) if user_id else "Mavjud emas"

        text = (
            f"🚨 <b>DIQQAT! FIRIBGARLIK HAQIDA OGOHLANTIRISH!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>[ 🚫 QORA RO'YXATGA KIRITILDI ]</b>\n\n"
            f"👤 <b>Foydalanuvchi:</b> {u_tag}\n"
            f"🆔 <b>Telegram ID:</b> <code>{id_str}</code>\n"
            f"⚠️ <b>Sabab:</b> <i>{esc_html(reason)}</i>\n"
            f"📅 <b>Sana va vaqt:</b> <code>{now_str}</code>\n"
            f"🤖 <b>Kafillik xizmati:</b> {bot_un}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>OGOHLANTIRISH:</b> Ushbu foydalanuvchi bilan savdo qilmang va undan uzoq yuring! Firibgarlardan ehtiyot bo'ling.\n"
            f"🛡 <i>Garant xizmati sizning mablag'ingizni 100% xavfsiz saqlaydi.</i>"
        )
        await bot.send_message(chat_id, text)
    except Exception as e:
        logger.warning(f"Isbotlar kanaliga firibgar yuborishda xato: {e}")

# ============================ 6. ASINXRON FON TAYMERLARI ============================
async def activate_paid_deal(deal_id: str, edit_call: Optional[CallbackQuery] = None, state: Optional[FSMContext] = None) -> bool:
    deal = db.get_deal(deal_id)
    if not deal or deal["status"] != "waiting_payment":
        return False

    now_s = datetime.now(TZ).isoformat()
    db.q("UPDATE deals SET status='in_trade', updated_at=? WHERE deal_id=?", (now_s, deal_id), commit=True)

    buyer_id = deal["buyer_id"]
    seller_tag = deal["seller_username"]
    title = deal["title"]
    d_id = deal["deal_id"]
    total = deal["total_to_pay"]

    if deal["mode"] == "group":
        if state:
            await state.set_state(CreateDealFSM.group_link)
            await state.update_data(active_deal_id=d_id)
        else:
            try:
                buyer_state = dp.fsm.get_context(bot=bot, chat_id=buyer_id, user_id=buyer_id)
                await buyer_state.set_state(CreateDealFSM.group_link)
                await buyer_state.update_data(active_deal_id=d_id)
            except Exception:
                pass

        text = (
            f"{E('✅')} <b>TO'LOV MUVAFFAQIYATLI QABUL QILINDI! (#{d_id})</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💵 <b>To'langan summa:</b> <b>{fmt(total)} so'm</b> (Muzlatildi 🔒)\n"
            f"{E('📦')} <b>Mahsulot:</b> <b>{esc_html(title)}</b>\n\n"
            f"Endi meni guruhingizga qo'shishingiz va menga <b>ADMIN HUQUQINI</b> berishingiz kerak.\n\n"
            f"👉 <b>Menga guruhingizning taklif havolasini (linkini) yuboring:</b>\n"
            f"<i>(Masalan: https://t.me/+xxxxxx yoki https://t.me/guruh_nomi)</i>"
        )
        if edit_call:
            try:
                await edit_call.message.edit_text(text)
            except Exception:
                await bot.send_message(buyer_id, text)
        else:
            await bot.send_message(buyer_id, text)
    else:
        bot_info = await bot.get_me()
        invite_link = f"https://t.me/{bot_info.username}?start=deal_{d_id}"
        text = (
            f"{E('✅')} <b>TO'LOV MUVAFFAQIYATLI QABUL QILINDI VA MUZLATILDI! (#{d_id})</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💵 <b>To'langan summa:</b> <b>{fmt(total)} so'm</b> (Kafil hisobida xavfsiz muzlatildi 🔒)\n"
            f"{E('📦')} <b>Mahsulot:</b> <b>{esc_html(title)}</b>\n\n"
            f"Endi sotuvchi @{esc_html(seller_tag)} ga quyidagi ulanish havolasini yuboring:\n"
            f"👉 <code>{invite_link}</code>\n"
            f"<i>(Havola ustiga bosing — avtomatik nusxalanadi!)</i>\n\n"
            f"Sotuvchi havola orqali botga kirishi bilan bot ichidagi xavfsiz chat ishga tushadi."
        )
        if edit_call:
            try:
                await edit_call.message.edit_text(text)
            except Exception:
                await bot.send_message(buyer_id, text)
        else:
            await bot.send_message(buyer_id, text)

    # Sotuvchiga ham xabarnoma berish (agar uning IDsi ma'lum bo'lsa)
    if deal.get("seller_id"):
        try:
            await bot.send_message(
                deal["seller_id"],
                f"🎉 <b>Xaridor to'lovni amalga oshirdi! (#{d_id})</b>\n"
                f"Pul kafil hisobida xavfsiz muzlatildi 🔒.\n"
                f"Tovar/xizmatni topshirishga tayyor turing."
            )
        except Exception:
            pass

    # Taklif qilgan foydalanuvchiga savdo mukofoti (kamida 20 000 so'mlik savdoga 1000 so'm):
    deal_amt = deal.get("amount", 0)
    if deal_amt >= 20000:
        ref_row = db.q("SELECT * FROM referrals WHERE referred_id=? AND deal_reward_given=0", (buyer_id,), one=True)
        if ref_row:
            referrer_id = ref_row["referrer_id"]
            now_s = datetime.now(TZ).isoformat()
            db.q("UPDATE users SET referral_balance=referral_balance+1000 WHERE user_id=?", (referrer_id,), commit=True)
            db.q("UPDATE referrals SET deal_reward_given=1, updated_at=? WHERE id=?", (now_s, ref_row["id"]), commit=True)
            try:
                await bot.send_message(
                    referrer_id,
                    f"🎉 <b>REFERAL SAVDO MUKOFOTI: +1 000 so'm!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Siz taklif qilgan a'zo #{d_id} raqamli savdo uchun <b>{fmt(deal_amt)} so'm</b> to'lov qildi!\n"
                    f"💰 Hisobingizga <b>+1 000 so'm</b> mukofot qo'shildi!"
                )
            except Exception:
                pass

    return True

async def deal_auto_payment_watcher(deal_id: str):
    """
    To'lov hisobi ochilgach, 5 daqiqa (300 soniya) davomida har 3 soniyada
    TolovAPI.uz dan to'lov tushganini avtomatik tekshiruvchi tezyurar fon taymeri.
    Pul kartaga tushishi bilanoq xaridor tugmani bosishini kutmasdan darhol savdoni faollashtiradi!
    """
    start_time = time.time()
    while time.time() - start_time < 300:
        await asyncio.sleep(3)
        deal = db.get_deal(deal_id)
        if not deal or deal["status"] != "waiting_payment":
            return  # Bitim allaqachon to'langan yoki bekor qilingan

        payment_id = deal.get("payment_id")
        if payment_id:
            try:
                chk = await check_payment_status_async(payment_id)
                if chk and chk.get("paid") is True and not chk.get("raw", {}).get("test", False):
                    logger.info(f"Avtomatik tezkor to'lov aniqlandi: #{deal_id}")
                    await activate_paid_deal(deal_id)
                    return
            except Exception as e:
                logger.error(f"Watcher tekshiruv xatosi (#{deal_id}): {e}")

    # Agar 5 daqiqa ichida to'lov qilinmasa - bekor qilinadi
    deal = db.get_deal(deal_id)
    if deal and deal["status"] == "waiting_payment":
        now_s = datetime.now(TZ).isoformat()
        db.q("UPDATE deals SET status='cancelled', updated_at=? WHERE deal_id=?", (now_s, deal_id), commit=True)
        if deal.get("payment_id"):
            await cancel_payment_async(deal["payment_id"])
        try:
            await bot.send_message(
                deal["buyer_id"],
                f"⏱ <b>5 DAQIQA VAQT TUGADI! (#{deal_id})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Belgilangan 5 daqiqa ichida to'lov qilinmagani sababli to'lov hisobi avtomatik <b>bekor qilindi</b>."
            )
        except Exception:
            pass

async def global_payment_watcher_loop():
    """
    Doimiy ishlovchi fon xizmati:
    Har 5 soniyada bazadagi barcha 'waiting_payment' holatidagi bitimlarni
    TolovAPI orqali tekshirib boradi.
    1. Agar to'lov qilingan bo'lsa (paid) -> Foydalanuvchi tugma bosishini kutmasdan darhol savdoni faollashtiradi!
    2. Agar hisob ochilganiga 5 daqiqa (300 soniya) dan oshgan bo'lsa -> Bitimni avtomatik bekor qiladi va xaridorni ogohlantiradi.
    Render qayta ishga tushganda (restart) ham barcha ochiq bitimlarni avtomatik o'z nazoratiga oladi.
    """
    logger.info("Global TolovAPI to'lov kuzatuvchisi (watcher) loopi faollashtirildi.")
    while True:
        try:
            await asyncio.sleep(5)
            pending_deals = db.q("SELECT * FROM deals WHERE status='waiting_payment'")
            if not pending_deals:
                continue

            now_dt = datetime.now(TZ)

            for deal in pending_deals:
                deal_id = deal["deal_id"]
                payment_id = deal.get("payment_id")
                if not payment_id:
                    continue

                # 1. TolovAPI dan holatni tekshirish
                try:
                    chk = await check_payment_status_async(payment_id)
                    if chk and chk.get("paid") is True and not chk.get("raw", {}).get("test", False):
                        logger.info(f"Global watcher: To'lov muvaffaqiyatli aniqlandi: #{deal_id}")
                        await activate_paid_deal(deal_id)
                        continue
                except Exception as ex:
                    logger.error(f"Global watcher tekshiruv xatosi (#{deal_id}): {ex}")

                # 2. 5 daqiqa (300 soniya) dan oshgan bo'lsa - bekor qilish
                created_str = deal.get("payment_created_at") or deal.get("created_at")
                age_seconds = 0
                if created_str:
                    try:
                        c_dt = datetime.fromisoformat(created_str)
                        age_seconds = (now_dt - c_dt).total_seconds()
                    except Exception:
                        age_seconds = 0

                if age_seconds > 300:
                    now_s = now_dt.isoformat()
                    db.q("UPDATE deals SET status='cancelled', updated_at=? WHERE deal_id=?", (now_s, deal_id), commit=True)
                    await cancel_payment_async(payment_id)
                    try:
                        await bot.send_message(
                            deal["buyer_id"],
                            f"⏱ <b>5 DAQIQA VAQT TUGADI! (#{deal_id})</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"Belgilangan 5 daqiqa ichida to'lov qilinmagani sababli to'lov hisobi avtomatik <b>bekor qilindi</b>."
                        )
                    except Exception:
                        pass
        except Exception as e:
            logger.error(f"global_payment_watcher_loop xatosi: {e}")

deal_5min_timer = deal_auto_payment_watcher

async def complaints_auto_expire_loop():
    """5 kunda arizaga javob bermagan sotuvchini avtomatik qora ro'yxatga kirituvchi loop."""
    while True:
        try:
            await asyncio.sleep(600)
            now_s = datetime.now(TZ).isoformat()
            expired = db.q("SELECT * FROM complaints WHERE status='pending' AND deadline_at <= ?", (now_s,))
            for c in expired:
                db.q("UPDATE complaints SET status='blacklisted' WHERE id=?", (c["id"],), commit=True)
                db.add_to_blacklist(
                    user_id=c["accused_id"],
                    username=c["accused_username"],
                    reason=f"Ariza #{c['id']} bo'yicha 5 kunda javob bermagan: {c['reason']}",
                    deal_id=c["deal_id"] or "",
                    added_by="complaint_deadline"
                )
                try:
                    await post_blacklist_to_proofs_channel(
                        user_id=c["accused_id"],
                        username=c["accused_username"],
                        reason=f"Ariza #{c['id']} bo'yicha 5 kunda javob bermagan: {c['reason']}"
                    )
                except Exception:
                    pass
                try:
                    await bot.send_message(
                        c["complainant_id"],
                        f"⚖️ <b>ARIZA BO'YICHA QAROR: #{c['id']}</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"Sotuvchi @{esc_html(c['accused_username'])} 5 kun ichida javob bermadi va "
                        f"butunlay <b>QORA RO'YXATGA</b> kiritildi!"
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.error(f"complaints loop xatosi: {e}")

async def referral_leave_checker_loop():
    """Kanaldan chiqib ketgan referallarni tekshiruvchi loop."""
    while True:
        try:
            await asyncio.sleep(1800)
            channels = db.q("SELECT * FROM mandatory_channels")
            if not channels:
                continue
            active_refs = db.q("SELECT * FROM referrals WHERE status='rewarded'")
            for r in active_refs:
                uid = r["referred_id"]
                is_sub, _ = await check_user_subscribed(uid)
                if not is_sub:
                    await penalize_referral_if_left(uid)
        except Exception as e:
            logger.error(f"referral checker loop xatosi: {e}")

async def channel_autopost_loop():
    """Ulangan kanallarga har 1 soatda avtomatik reklama va referal havolasini yuboruvchi loop."""
    while True:
        try:
            await asyncio.sleep(60)
            interval_hours = float(db.get_setting("channel_post_interval_hours", "1"))
            interval_secs = int(interval_hours * 3600)

            active_channels = db.get_active_user_channels()
            now = datetime.now(TZ)
            bot_info = await bot.get_me()
            bot_un = bot_info.username or "KafilBot"
            ad_photo = db.get_setting("channel_ad_photo", "")

            for ch in active_channels:
                cid = ch["channel_id"]
                owner_id = ch["user_id"]
                last_s = ch["last_post_at"]
                should_post = False
                if not last_s:
                    should_post = True
                else:
                    try:
                        last_dt = datetime.fromisoformat(last_s)
                        if (now - last_dt).total_seconds() >= interval_secs:
                            should_post = True
                    except Exception:
                        should_post = True

                if should_post:
                    ref_link = f"https://t.me/{bot_un}?start=ref_{owner_id}"
                    post_text = (
                        f"🛡 <b>XAVFSIZ VA ISHONCHLI SAVDO (GARANT) BOTI!</b>\n\n"
                        f"Ushbu bot orqali begona odamlar bilan har qanday savdolarni (akkaunt, kanal, xizmatlar) "
                        f"100% ishonchli va xavfsiz amalga oshirishingiz mumkin!\n\n"
                        f"💰 Shuningdek, botga do'stlaringizni taklif qilib, har bir a'zo uchun pul ishlashingiz mumkin.\n\n"
                        f"👇 <b>Botni ishga tushirish uchun bosing:</b>\n"
                        f"{ref_link}"
                    )
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="🚀 Botga kirish va pul ishlash", url=ref_link)]
                    ])
                    target_cid = int(cid) if str(cid).lstrip("-").isdigit() else cid
                    try:
                        if ad_photo:
                            await bot.send_photo(target_cid, photo=ad_photo, caption=post_text, reply_markup=kb)
                        else:
                            await bot.send_message(target_cid, text=post_text, reply_markup=kb)
                        db.update_channel_last_post(cid)
                    except Exception as e:
                        logger.warning(f"Kanalga avtopost xatosi ({cid}): {e}")
                        if any(err in str(e).lower() for err in ["chat not found", "forbidden", "bot was kicked", "not an administrator"]):
                            db.q("UPDATE user_channels SET is_active=0 WHERE channel_id=?", (cid,), commit=True)
        except Exception as exc:
            logger.error(f"channel_autopost_loop xatosi: {exc}")

async def daily_admin_backup_loop():
    """Har 24 soatda adminlarga to'liq tizim zaxira nusxasini yuboruvchi fon vazifasi."""
    while True:
        try:
            await asyncio.sleep(86400)
            now_dt = datetime.now(TZ)
            now_str = now_dt.strftime("%Y-%m-%d_%H-%M-%S")
            backup_bytes = db.export_full_system_backup_json()
            doc = BufferedInputFile(backup_bytes, filename=f"system_full_backup_{now_str}.json")

            total_u = db.q("SELECT COUNT(*) c FROM users", one=True)["c"]
            total_d = db.q("SELECT COUNT(*) c FROM deals", one=True)["c"]
            total_ch = db.q("SELECT COUNT(*) c FROM user_channels WHERE is_active=1", one=True)["c"]
            caption = (
                f"🗄 <b>KUNLIK AVTOMATIK TIZIM ZAXIRASI</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📅 <b>Sana va vaqt:</b> <code>{now_dt.strftime('%d.%m.%Y %H:%M:%S')}</code>\n"
                f"👥 <b>Foydalanuvchilar:</b> {total_u} ta\n"
                f"📦 <b>Bitimlar:</b> {total_d} ta\n"
                f"📢 <b>Ulangan kanallar:</b> {total_ch} ta\n"
                f"💾 <b>Hajmi:</b> {len(backup_bytes)} bayt\n\n"
                f"⚠️ <i>Render yangilanganda yoki ma'lumotlar o'chganda, ushbu faylni "
                f"Admin Panel -> «📤 To'liq Zaxirani Tiklash» orqali yuklab barcha jadvallarni qayta tiklashingiz mumkin.</i>"
            )
            for a_id in ADMIN_IDS:
                try:
                    await bot.send_document(a_id, document=doc, caption=caption)
                except Exception as e:
                    logger.warning(f"Kunlik zaxira nusxani adminga ({a_id}) yuborib bo'lmadi: {e}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"daily_admin_backup_loop xatosi: {e}")
            await asyncio.sleep(60)


# ============================ 7. BUYRUQLAR VA BEKOR QILISH ============================
@router.message(StateFilter("*"), Command("cancel"))
@router.message(StateFilter("*"), F.text.contains("Bekor") | F.text.contains("𝗕𝗲𝗸𝗼𝗿") | F.text.startswith("❌"))
async def universal_cancel_handler(msg: Message, state: FSMContext):
    """Har qanday amaliyotni bekor qilib asosiy menyuga qaytaruvchi universal handler."""
    await state.clear()
    await msg.answer(
        "❌ <b>Barcha amallar bekor qilindi.</b>\n\n"
        "Siz <b>Asosiy Menyu</b>dasiz. Kerakli bo'limni tanlang:",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

@router.callback_query(F.data == "cancel_fsm")
async def cancel_fsm_callback(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer("Bekor qilindi.")
    await call.message.edit_text("❌ <b>Amaliyot bekor qilindi.</b>")

@router.message(StateFilter("*"), CommandStart())
async def start_cmd(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    username = msg.from_user.username or ""
    full_name = msg.from_user.full_name or "Foydalanuvchi"

    args = msg.text.split(maxsplit=1)[1] if len(msg.text.split()) > 1 else ""
    referred_by = None

    source_ch_id = None
    if args.startswith("ref_"):
        ref_raw = args.replace("ref_", "").strip()
        if ref_raw.isdigit() and int(ref_raw) != uid:
            referred_by = int(ref_raw)
    elif args.startswith("ch_"):
        parts = args.split("_")
        if len(parts) >= 3 and parts[-1].isdigit():
            r_id = int(parts[-1])
            if r_id != uid:
                referred_by = r_id
                source_ch_id = "_".join(parts[1:-1])

    if referred_by:
        if not source_ch_id:
            user_ch = db.q("SELECT channel_id FROM user_channels WHERE user_id=? AND is_active=1 LIMIT 1", (referred_by,), one=True)
            if user_ch:
                source_ch_id = user_ch["channel_id"]

        exists = db.q("SELECT id FROM referrals WHERE referred_id=?", (uid,), one=True)
        if not exists:
            db.q("INSERT INTO referrals (referrer_id, referred_id, source_channel_id, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                 (referred_by, uid, source_ch_id, datetime.now(TZ).isoformat()), commit=True)

    db.ensure_user(uid, username, full_name, referred_by)

    # Sotuvchi bitim havolasi orqali kirgan holat: /start deal_K12345
    if args.startswith("deal_"):
        d_id = args.replace("deal_", "").strip()
        deal = db.get_deal(d_id)
        if deal:
            if deal["buyer_id"] == uid:
                await msg.answer("⚠️ <b>Siz ushbu bitimning xaridorisiz. Sotuvchi ushbu havola orqali ulanishi kerak.</b>", reply_markup=main_menu_keyboard(uid))
                return
            now_s = datetime.now(TZ).isoformat()
            clean_un = (username or "").lstrip("@")
            db.q("UPDATE deals SET seller_id=?, seller_username=?, updated_at=? WHERE deal_id=?", (uid, clean_un, now_s, d_id), commit=True)
            await msg.answer(
                f"🤝 <b>SIZ SAVDOGA SOTUVCHI SIFATIDA QO'SHILDINGIZ! (#{d_id})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📦 <b>Tovar:</b> <b>{esc_html(deal['title'])}</b>\n"
                f"💵 <b>Siz oladigan sof summa:</b> <b>{fmt(deal['amount'])} so'm</b>\n"
                f"🛒 <b>Xaridor:</b> @{esc_html(deal['buyer_username'])}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🔒 <b>Pul kafil hisobida xavfsiz muzlatilgan!</b>\n"
                f"Siz bemalol tovaringizni (akkaunt/kanal/kod) xaridorga taqdim etishingiz mumkin.\n"
                f"Xaridor tovarni tekshirib olgach rozilik berishi bilan pul kartangizga o'tkaziladi.",
                reply_markup=main_menu_keyboard(uid)
            )
            try:
                await bot.send_message(
                    deal["buyer_id"],
                    f"🎉 <b>Sotuvchi @{esc_html(clean_un)} savdoga qo'shildi! (#{d_id})</b>\n"
                    f"Sotuvchi bilan bot ichidagi xavfsiz chat orqali muloqot qilishingiz mumkin."
                )
            except Exception:
                pass
            return

    # Majburiy obuna tekshiruvi
    is_sub, missing = await check_user_subscribed(uid)
    if not is_sub:
        kb = []
        for ch in missing:
            kb.append([InlineKeyboardButton(text=f"📢 {ch['channel_title']}", url=ch["invite_link"])])
        kb.append([InlineKeyboardButton(text="✅ Obunani tekshirish", callback_data="check_sub")])
        await msg.answer(
            f"👋 <b>Assalomu alaykum, {esc_html(full_name)}!</b>\n\n"
            f"Botdan to'liq foydalanish va kafolatli savdolarni amalga oshirish uchun quyidagi rasmiy kanallarga a'zo bo'ling:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
        )
        return

    # Telefon raqami tekshiruvi
    u = db.get_user(uid)
    if not u or not u["phone_number"]:
        phone_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True
        )
        await msg.answer(
            f"📱 <b>TELEFON RAQAMINGIZNI TASDIQLANG</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Assalomu alaykum, <b>{esc_html(full_name)}</b>!\n\n"
            f"Kafillik xizmati xavfsizligini ta'minlash va firibgarlikning oldini olish uchun "
            f"telefon raqamingizni tasdiqlashingiz shart.\n\n"
            f"👇 <b>Raqamingizni quyidagi 2 usuldan biri orqali tasdiqlang:</b>\n"
            f"1️⃣ Pastdagi <b>«📱 Telefon raqamni yuborish»</b> tugmasini bosing;\n"
            f"2️⃣ Yoki raqamingizni yozib yuboring (Masalan: <code>+998901234567</code> yoki <code>901234567</code>).",
            reply_markup=phone_kb
        )
        return

    await reward_referral_if_eligible(uid)

    # Qora ro'yxat tekshiruvi
    banned, b_reason = db.is_blacklisted(user_id=uid, username=username)
    if banned:
        await msg.answer(
            f"🚫 <b>DIQQAT: Sizning hisobingiz QORA RO'YXATGA tushgan!</b>\n"
            f"Sabab: <i>{esc_html(b_reason)}</i>\n\n"
            f"Sizga ushbu bot xizmatlaridan foydalanish qat'iyan taqiqlanadi."
        )
        return

    ref_reward_now = db.get_setting("referral_reward_amount", "100")
    text = (
        f"{E('🛡')} <b>KAFOLATLI SAVDO (ESCROW / GARANT) TIZIMI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👋 <b>Assalomu alaykum, {esc_html(full_name)}!</b>\n\n"
        f"Bu yerda siz har qanday <b>Telegram kanal</b>, <b>akkaunt</b>, <b>kodlar</b> yoki <b>onlayn xizmatlarni</b> 100% ishonchli va kafolatlangan holatda xavfsiz sotib olishingiz yoki sotishingiz mumkin.\n\n"
        f"💎 <b>BOT IMTIYOZLARI VA QULAYLIKLARI:</b>\n"
        f"├ {E('🎁')} <b>1-savdongiz:</b> <b>MUTLAQO BEPUL (0% komissiya)</b>\n"
        f"├ 🤖 <b>AI Qorovul:</b> <b>Gemini 2.5 Flash intellekti nazoratida</b>\n"
        f"├ {E('👥')} <b>Referal tizimi:</b> <b>Do'stlaringiz uchun har safar +{fmt(ref_reward_now)} so'm</b>\n"
        f"└ ⚡️ <b>Tezkor to'lovlar:</b> <b>TolovAPI.uz orqali to'liq avtomatlashgan</b>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 <b>Quyidagi menyudan kerakli bo'limni tanlang:</b>"
    )
    await msg.answer(text, reply_markup=main_menu_keyboard(uid))

@router.callback_query(F.data == "check_sub")
async def callback_check_sub(call: CallbackQuery):
    uid = call.from_user.id
    is_sub, missing = await check_user_subscribed(uid)
    if not is_sub:
        await call.answer("⚠️ Hali barcha kanallarga a'zo bo'lmadingiz! Iltimos, ko'rsatilgan kanallarga a'zo bo'lib qayta bosing.", show_alert=True)
        return

    u = db.get_user(uid)
    if not u or not u["phone_number"]:
        await call.answer("✅ Kanallarga obuna tasdiqlandi!", show_alert=False)
        try:
            await call.message.delete()
        except Exception:
            pass
        phone_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True
        )
        await call.message.answer(
            f"📱 <b>TELEFON RAQAMINGIZNI TASDIQLANG</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Kanallarga muvaffaqiyatli a'zo bo'ldingiz!\n\n"
            f"Kafillik xizmati xavfsizligini ta'minlash uchun telefon raqamingizni tasdiqlang.\n\n"
            f"👇 <b>Raqamingizni quyidagi 2 usuldan biri orqali tasdiqlang:</b>\n"
            f"1️⃣ Pastdagi <b>«📱 Telefon raqamni yuborish»</b> tugmasini bosing;\n"
            f"2️⃣ Yoki raqamingizni yozib yuboring (Masalan: <code>+998901234567</code> yoki <code>901234567</code>).",
            reply_markup=phone_kb
        )
        return

    await call.answer("✅ Rahmat! Obuna tasdiqlandi.", show_alert=False)
    await reward_referral_if_eligible(uid)
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "🎉 <b>Obuna muvaffaqiyatli tasdiqlandi!</b>\nKafil botining barcha imkoniyatlaridan to'liq foydalanishingiz mumkin.",
        reply_markup=main_menu_keyboard(uid)
    )

def clean_phone_number(raw: str) -> Optional[str]:
    """Tozalangan va xalqaro formatdagi telefon raqamini qaytaradi."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    if not digits:
        return None
    if len(digits) == 9:
        return f"+998{digits}"
    if len(digits) == 12 and digits.startswith("998"):
        return f"+{digits}"
    if 7 <= len(digits) <= 15:
        return f"+{digits}"
    return None

def is_user_unverified(msg: Message) -> bool:
    if not msg.from_user:
        return False
    u = db.get_user(msg.from_user.id)
    return not (u and u["phone_number"])

@router.message(StateFilter("*"), F.contact)
async def contact_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    contact = msg.contact
    if not contact:
        return

    raw = contact.phone_number or ""
    phone = clean_phone_number(raw) or (f"+{raw}" if not str(raw).startswith("+") else str(raw))
    
    try:
        db.update_user_phone(uid, phone)
    except Exception as err:
        logger.error(f"update_user_phone xatosi: {err}")

    # 1. FOYDALANUVCHIGA DARHOL JAVOB BERIB ASOSIY MENYUNI OCHAMIZ
    await msg.answer(
        f"✅ <b>TELEFON RAQAMINGIZ TASDIQLANDI!</b>\n"
        f"📱 Raqam: <code>{phone}</code>\n\n"
        f"Kafil botining barcha imkoniyatlaridan to'liq va xavfsiz foydalanishingiz mumkin.",
        reply_markup=main_menu_keyboard(uid)
    )

    # 2. Referal mukofotini xavfsiz hisoblaymiz (foydalanuvchiga ta'sir qilmaydi)
    try:
        await reward_referral_if_eligible(uid)
    except Exception as exc:
        logger.error(f"Referal mukofotlash xatosi: {exc}")

@router.message(StateFilter("*"), lambda m: is_user_unverified(m) and bool(m.text and not m.text.startswith("/")))
async def unverified_user_text_phone_handler(msg: Message, state: FSMContext):
    uid = msg.from_user.id
    raw_text = (msg.text or "").strip()

    phone = clean_phone_number(raw_text)
    if phone:
        await state.clear()
        try:
            db.update_user_phone(uid, phone)
        except Exception as err:
            logger.error(f"update_user_phone xatosi: {err}")

        # 1. DARHOL Asosiy menyuni ochamiz
        await msg.answer(
            f"✅ <b>TELEFON RAQAMINGIZ TASDIQLANDI!</b>\n"
            f"📱 Raqam: <code>{phone}</code>\n\n"
            f"Kafil botining barcha imkoniyatlaridan to'liq va xavfsiz foydalanishingiz mumkin.",
            reply_markup=main_menu_keyboard(uid)
        )

        # 2. Referal mukofotini xavfsiz hisoblaymiz
        try:
            await reward_referral_if_eligible(uid)
        except Exception as exc:
            logger.error(f"Referal mukofotlash xatosi: {exc}")
        return

    phone_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True
    )
    await msg.answer(
        "📱 <b>TELEFON RAQAMINGIZNI TASDIQLANG:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Botdan foydalanish uchun telefon raqamingizni tasdiqlashingiz shart.\n\n"
        "1️⃣ Pastdagi <b>«📱 Telefon raqamni yuborish»</b> tugmasini bosing;\n"
        "2️⃣ Yoki raqamingizni chatga yozib yuboring:\n"
        "👉 Masalan: <code>+998901234567</code> yoki <code>901234567</code>",
        reply_markup=phone_kb
    )

# ============================ 8. 1-TUGMA: 📜 TARIX ============================
@router.message(StateFilter("*"), F.text.contains("Tarix") | F.text.contains("𝗧𝗮𝗿𝗶𝘅"))
async def history_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    deals = db.q("SELECT * FROM deals WHERE buyer_id=? OR seller_id=? ORDER BY updated_at DESC LIMIT 10", (uid, uid))
    if not deals:
        await msg.answer(
            "📂 <b>Sizda hali hech qanday savdolar tarixi mavjud emas.</b>\n\n"
            "Yangi xavfsiz bitim boshlash uchun pastdagi <b>«🤝 𝗬𝗮𝗻𝗴𝗶 𝗦𝗮𝘃𝗱𝗼 𝗢𝗰𝗵𝗶𝘀𝗵»</b> tugmasini bosing.",
            reply_markup=main_menu_keyboard(uid)
        )
        return

    text = f"{E('📜')} <b>SIZNING SAVDOLARINGIZNING TO'LIQ TARIXI:</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    kb = []
    status_uz = {
        "created": f"🆕 Yaratildi",
        "waiting_payment": f"{E('💳')} To'lov kutilmoqda",
        "in_trade": "🔒 Muzlatilgan (Topshirilmoqda)",
        "completed": f"{E('✅')} Muvaffaqiyatli yakunlandi",
        "dispute": f"{E('🚨')} Nizoli / Shikoyat holatida",
        "cancelled": "❌ Bekor qilindi",
        "refunded": "↩️ Pul qaytarildi"
    }
    for d in deals:
        role = "🛒 <b>Xaridor</b>" if d["buyer_id"] == uid else "💼 <b>Sotuvchi</b>"
        st = status_uz.get(d["status"], d["status"])
        created_date = (d["created_at"] or "")[:16].replace("T", " ")
        text += (
            f"🔹 <b>Bitim ID:</b> <code>#{d['deal_id']}</code> | <b>{st}</b>\n"
            f"├ {E('📦')} <b>Tovar:</b> <b>{esc_html(d['title'])}</b>\n"
            f"├ 💵 <b>Summa:</b> <b>{fmt(d['amount'])} so'm</b> ({role})\n"
            f"└ 📅 <b>Sana:</b> <b>{created_date}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        row = [
            InlineKeyboardButton(text=f"🔎 𝗕𝗮𝘁𝗮𝗳𝘀𝗶𝗹: #{d['deal_id']}", callback_data=f"deal_detail:{d['deal_id']}")
        ]
        if d["status"] in ("in_trade", "completed", "dispute"):
            row.append(InlineKeyboardButton(text="⚖️ 𝗔𝗿𝗶𝘇𝗮 𝗯𝗲𝗿𝗶𝘀𝗵", callback_data=f"file_comp:{d['deal_id']}"))
        kb.append(row)

    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data.startswith("deal_detail:"))
async def deal_detail_callback(call: CallbackQuery):
    await call.answer()
    d_id = call.data.split(":")[1]
    deal = db.get_deal(d_id)
    if not deal:
        await call.message.answer("⚠️ Bitim topilmadi.")
        return

    messages = db.get_deal_messages(d_id)
    chat_log = ""
    if messages:
        for m in messages:
            time_part = (m["created_at"] or "")[11:16]
            chat_log += f"[{time_part}] <b>{esc_html(m['sender_tag'])}:</b> {esc_html(m['message_text'])}\n"
    else:
        chat_log = "<i>(Chat yozishmalari mavjud emas)</i>\n"

    created_date = (deal["created_at"] or "")[:19].replace("T", " ")
    updated_date = (deal["updated_at"] or "")[:19].replace("T", " ")

    text = (
        f"📄 <b>SAVDO TAFSILOTLARI VA YOZISHMALAR LOGI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Bitim ID:</b> <code>#{deal['deal_id']}</code>\n"
        f"📦 <b>Tovar / Xizmat:</b> <b>{esc_html(deal['title'])}</b>\n"
        f"💵 <b>Kelishilgan summa:</b> <b>{fmt(deal['amount'])} so'm</b>\n"
        f"💼 <b>Kafil komissiyasi:</b> <b>{fmt(deal['fee'])} so'm</b>\n"
        f"💰 <b>Jami to'langan depozit:</b> <b>{fmt(deal['total_to_pay'])} so'm</b>\n"
        f"🔒 <b>Holati:</b> <b>{deal['status'].upper()}</b>\n"
        f"📅 <b>Boshlangan vaqti:</b> <b>{created_date}</b>\n"
        f"🔄 <b>Oxirgi yangilanish:</b> <b>{updated_date}</b>\n"
        f"🛒 <b>Xaridor:</b> @{esc_html(deal['buyer_username'] or 'mavjud emas')} (ID: <code>{deal['buyer_id']}</code>)\n"
        f"💼 <b>Sotuvchi:</b> @{esc_html(deal['seller_username'] or 'mavjud emas')} (ID: <code>{deal['seller_id'] or 'nomalum'}</code>)\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💬 <b>CHAT YOZISHMALARI ARXIVI:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{chat_log}"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )
    kb = [
        [InlineKeyboardButton(text="⚖️ 𝗨𝘀𝗵𝗯𝘂 𝘀𝗮𝘃𝗱𝗼 𝗯𝗼'𝘆𝗶𝗰𝗵𝗮 𝗮𝗿𝗶𝘇𝗮 𝗯𝗲𝗿𝗶𝘀𝗵", callback_data=f"file_comp:{d_id}")]
    ]
    await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data.startswith("file_comp:"))
async def file_comp_deal_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    d_id = call.data.split(":")[1]
    deal = db.get_deal(d_id)
    if not deal:
        await call.message.answer("Bitim topilmadi.")
        return

    uid = call.from_user.id
    is_buyer = (uid == deal["buyer_id"])
    target_username = deal["seller_username"] if is_buyer else deal["buyer_username"]
    target_id = deal["seller_id"] if is_buyer else deal["buyer_id"]

    await state.set_state(SOSFSM.deal_complaint_reason)
    await state.update_data(comp_deal_id=d_id, comp_target_un=target_username, comp_target_id=target_id)

    await call.message.answer(
        f"🚨 <b>#{d_id} RAQAMLI BITIM BO'YICHA ARIZA QOLDIRISH</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Savdo: <b>{esc_html(deal['title'])}</b>\n"
        f"Summa: <b>{fmt(deal['amount'])} so'm</b>\n"
        f"Ikkinchi tomon: @{esc_html(target_username or 'nomalum')}\n\n"
        f"📝 <b>Ushbu savdo bo'yicha qanday muammo yoki aldov yuz berdi? Batafsil yozib bering:</b>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(SOSFSM.deal_complaint_reason)
async def process_deal_comp_reason(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    # Foydalanuvchi ma'lumotini tekshirish (AI / Validation)
    is_valid, err_msg, clean_reason = validate_user_input("complaint_reason", msg.text)
    if not is_valid:
        await msg.answer(err_msg)
        return

    data = await state.get_data()
    d_id = data["comp_deal_id"]
    target_un = data["comp_target_un"]
    target_id = data["comp_target_id"]
    await state.clear()

    comp_id = db.create_complaint(
        deal_id=d_id,
        complainant_id=msg.from_user.id,
        complainant_username=msg.from_user.username or "",
        accused_id=target_id,
        accused_username=target_un,
        reason=clean_reason
    )
    now_s = datetime.now(TZ).isoformat()
    db.q("UPDATE deals SET status='dispute', updated_at=? WHERE deal_id=?", (now_s, d_id), commit=True)

    deal = db.get_deal(d_id) or {"title": "Savdo", "amount": 0, "buyer_username": msg.from_user.username, "seller_username": target_un}
    ai_solution = ai_dispute_solver(deal, clean_reason)

    await msg.answer(
        f"🚨 <b>ARIZANGIZ QABUL QILINDI! (#{comp_id})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Bitim: <b>#{d_id}</b> nizoli (dispute) holatga o'tkazildi va pul kafil hisobida xavfsiz muzlatildi 🔒.\n\n"
        f"{ai_solution['full_message']}",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

    if target_id:
        try:
            await bot.send_message(
                target_id,
                f"⚠️ <b>DIQQAT: SIZNING USTINGIZDAN #{d_id} BITIM BO'YICHA ARIZA TUSHDI! (#{comp_id})</b>\n\n"
                f"{ai_solution['full_message']}"
            )
        except Exception:
            pass

    if deal.get("group_chat_id"):
        try:
            await bot.send_message(
                deal["group_chat_id"],
                f"🚨 <b>GURUH SAVDOSI BO'YICHA ARIZA QABUL QILINDI! (#{comp_id})</b>\n\n"
                f"{ai_solution['full_message']}"
            )
        except Exception:
            pass

    for a_id in ADMIN_IDS:
        try:
            await bot.send_message(
                a_id,
                f"🚨 <b>YANGI ARIZA (Bitim #{d_id}): #{comp_id}</b>\n"
                f"Kimdan: @{esc_html(msg.from_user.username or '')} (ID: <code>{msg.from_user.id}</code>)\n"
                f"Kimga: @{esc_html(target_un)} (ID: <code>{target_id or 'nomalum'}</code>)\n\n"
                f"{ai_solution['full_message']}"
            )
        except Exception:
            pass

# ============================ 9. 2-TUGMA: 🆘 SOS (YORDAM) ============================
@router.message(StateFilter("*"), F.text.contains("SOS") | F.text.contains("𝗦𝗢𝗦") | F.text.contains("Yordam") | F.text.contains("𝗬𝗼𝗿𝗱𝗮𝗺"))
async def sos_menu_handler(msg: Message, state: FSMContext):
    await state.clear()
    text = (
        f"{E('🆘')} <b>XAVFSIZLIK VA TEZKOR YORDAM MARKAZI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Assalomu alaykum! Sizga yordam berishdan mamnunmiz {E('🛡')}.\n\n"
        f"<b>Biz qanday xizmatlarni taqdim etamiz?</b>\n"
        f"├ 🤖 <b>Gemini 2.5 Flash AI:</b> <b>24/7 rejimida har qanday savolingizga javob beradi</b>\n"
        f"├ {E('🚨')} <b>Firibgarlik arizasi:</b> <b>Aldov holatlarida tekshiruv boshlaydi</b>\n"
        f"└ 👨‍💼 <b>Garant Admin:</b> <b>Insoniy professional yordam ko'rsatadi</b>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 <b>Quyidagi xizmat turidan birini tanlang:</b>"
    )
    kb = [
        [InlineKeyboardButton(text="💬 𝗚𝗲𝗺𝗶𝗻𝗶 𝗔𝗜 𝗯𝗶𝗹𝗮𝗻 𝘀𝗮𝘃𝗼𝗹-𝗷𝗮𝘃𝗼𝗯", callback_data="sos_ask_ai")],
        [InlineKeyboardButton(text="🚨 𝗠𝗲𝗻𝗶 𝘀𝗼𝘁𝘂𝘃𝗰𝗵𝗶 𝗮𝗹𝗱𝗮𝗱𝗶 (𝗔𝗿𝗶𝘇𝗮)", callback_data="sos_file_complaint")],
        [InlineKeyboardButton(text="📞 𝗥𝗮𝘀𝗺𝗶𝘆 𝗔𝗱𝗺𝗶𝗻 𝗯𝗶𝗹𝗮𝗻 𝗯𝗼𝗴'𝗹𝗮𝗻𝗶𝘀𝗵", callback_data="sos_contact_admin")]
    ]
    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data == "sos_ask_ai")
async def sos_ask_ai_click(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(SOSFSM.ai_query)
    await call.message.answer(
        "🤖 <b>GEMINI AI ASSISTENTI:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Qanday yordam bera olaman? Muammoingizni yoki savolingizni batafsil yozib qoldiring:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(SOSFSM.ai_query)
async def process_ai_query(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("❌ <b>Amaliyot bekor qilindi.</b>", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    user_query = msg.text.strip()
    wait_msg = await msg.answer("🤖 <i>Kafil AI assistenti javob tayyorlamoqda...</i>")

    ai_resp = await ask_gemini_ai(user_query)
    try:
        await wait_msg.delete()
    except Exception:
        pass

    ticket_id = db.q(
        "INSERT INTO ai_tickets (user_id, user_name, question, status, created_at) VALUES (?, ?, ?, 'open', ?)",
        (msg.from_user.id, msg.from_user.full_name or "Foydalanuvchi", user_query, datetime.now(TZ).isoformat()),
        commit=True
    )

    # Agar AI javobida ADMIN_GA_UZATISH bo'lsa (foydalanuvchi qat'iy adminga yozishni so'raganida)
    if "ADMIN_GA_UZATISH" in ai_resp:
        clean_resp = ai_resp.replace("ADMIN_GA_UZATISH", "").strip()
        await msg.answer(
            f"{clean_resp}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <i>Murojaatingiz administratorga yetkazildi. Admin javob berishi bilan bot sizga xabar yo'llaydi.</i>",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
        admin_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✍️ 𝗝𝗮𝘃𝗼𝗯 𝗯𝗲𝗿𝗶𝘀𝗵", callback_data=f"adm_reply_ticket:{ticket_id}")]
        ])
        for a_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    a_id,
                    f"🆘 <b>YANGI MUROJAAT (Adminga uzatildi): #{ticket_id}</b>\n"
                    f"Foydalanuvchi: <b>{esc_html(msg.from_user.full_name)}</b> (ID: <code>{msg.from_user.id}</code>)\n"
                    f"Murojaat:\n<i>{esc_html(user_query)}</i>",
                    reply_markup=admin_kb
                )
            except Exception:
                pass
        await state.clear()
        return

    # Normal javob bo'lsa: Foydalanuvchiga to'liq va chiroyli javob beriladi
    kb = [
        [InlineKeyboardButton(text="👨‍💼 𝗔𝗱𝗺𝗶𝗻𝗴𝗮 𝘆𝘂𝗯𝗼𝗿𝗶𝘀𝗵", callback_data=f"fwd_admin:{ticket_id}")],
        [InlineKeyboardButton(text="✅ 𝗧𝘂𝘀𝗵𝘂𝗻𝗮𝗿𝗹𝗶, 𝗿𝗮𝗵𝗺𝗮𝘁", callback_data="ai_resolved")]
    ]
    await msg.answer(
        f"{ai_resp}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Agar javob sizni qoniqtirmasa yoki qo'shimcha yordam kerak bo'lsa, quyidagi tugma orqali adminga yo'llashingiz mumkin.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )
    await state.clear()

@router.callback_query(F.data == "ai_resolved")
async def ai_resolved_cb(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer("Yordam berganimizdan xursandmiz!")
    await call.message.edit_text("✅ <b>Murojaatingiz yakunlandi.</b>\nYana qandaydir savollaringiz bo'lsa bemalol murojaat qiling!")

@router.callback_query(F.data.startswith("fwd_admin:"))
async def fwd_admin_cb(call: CallbackQuery, state: FSMContext):
    await call.answer("Murojaat adminga yuborildi.")
    t_id = int(call.data.split(":")[1])
    ticket = db.q("SELECT * FROM ai_tickets WHERE id=?", (t_id,), one=True)
    if not ticket:
        await call.message.answer("Murojaat topilmadi.")
        return

    await call.message.edit_text(
        "✅ <b>Murojaatingiz administratorga yetkazildi!</b>\n"
        "Admin javob yozishi bilan bot sizga xabarni darhol yetkazadi. Iltimos, kuting."
    )
    admin_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Javob yozish", callback_data=f"adm_reply_ticket:{t_id}")]
    ])
    for a_id in ADMIN_IDS:
        try:
            await bot.send_message(
                a_id,
                f"🆘 <b>YORDAM SO'ROVI: #{t_id}</b>\n"
                f"Foydalanuvchi: <b>{esc_html(ticket['user_name'])}</b> (ID: <code>{ticket['user_id']}</code>)\n"
                f"Savol / Muammo:\n<i>{esc_html(ticket['question'])}</i>",
                reply_markup=admin_kb
            )
        except Exception:
            pass

@router.callback_query(F.data == "sos_contact_admin")
async def sos_contact_admin_cb(call: CallbackQuery):
    await call.answer()
    admin_un = db.get_setting("admin_username", "")
    admin_id_s = db.get_setting("admin_id", "")

    if admin_un:
        clean_un = admin_un.lstrip("@")
        admin_link = f"https://t.me/{clean_un}"
        admin_display = f"@{clean_un}"
    elif admin_id_s and admin_id_s.isdigit():
        admin_link = f"tg://user?id={admin_id_s}"
        admin_display = "Rasmiy Garant Admin"
    else:
        admin_id = ADMIN_IDS[0] if ADMIN_IDS else 6125160021
        admin_link = f"tg://user?id={admin_id}"
        admin_display = "Rasmiy Garant Admin"

    await call.message.answer(
        f"📞 <b>ADMIN BILAN TO'G'RIDAN-TO'G'RI BOG'LANISH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Garant admin bilan to'g'ridan-to'g'ri bog'lanish uchun havola:\n"
        f"👉 <a href=\"{admin_link}\">{admin_display}</a>",
        disable_web_page_preview=True
    )

# SOS orqali "Meni sotuvchi aldadi" arizasi
@router.callback_query(F.data == "sos_file_complaint")
async def sos_complaint_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(SOSFSM.complaint_seller)
    await call.message.answer(
        "🚨 <b>FIRIBGARLIK BO'YICHA ARIZA QOLDIRISH</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Sizni qaysi sotuvchi aldadi?\n\n"
        "👉 <b>O'sha sotuvchining @username'ini kiriting:</b>\n"
        "<i>(Masalan: @sotuvchi_username)</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(SOSFSM.complaint_seller)
async def process_comp_seller(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_seller = validate_user_input(
        "seller_username",
        msg.text,
        {"self_username": msg.from_user.username, "self_id": msg.from_user.id}
    )
    if not is_valid:
        await msg.answer(err_msg)
        return

    await state.update_data(target_seller=clean_seller)
    await state.set_state(SOSFSM.complaint_reason)
    await msg.answer(
        f"Sotuvchi: <b>@{esc_html(clean_seller)}</b>\n\n"
        f"📝 <b>Endi qanday aldov sodir bo'lganini batafsil yozib bering:</b>\n"
        f"<i>(Masalan: Pul to'langanidan so'ng akkaunt parolini bermadi yoki noto'g'ri berdi)</i>"
    )

@router.message(SOSFSM.complaint_reason)
async def process_comp_reason(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_reason = validate_user_input("complaint_reason", msg.text)
    if not is_valid:
        await msg.answer(err_msg)
        return

    data = await state.get_data()
    seller_tag = data["target_seller"]
    await state.clear()

    seller_u = db.get_user_by_username(seller_tag)
    accused_id = seller_u["user_id"] if seller_u else None

    deadline = (datetime.now(TZ) + timedelta(days=5)).isoformat()
    comp_id = db.create_complaint(
        complainant_id=msg.from_user.id,
        complainant_username=msg.from_user.username or "",
        accused_username=seller_tag,
        accused_id=accused_id,
        reason=clean_reason,
        deal_id=""
    )
    db.q("UPDATE complaints SET deadline_at=? WHERE id=?", (deadline, comp_id), commit=True)

    fake_deal = {"title": "Xarid", "amount": 0, "buyer_username": msg.from_user.username, "seller_username": seller_tag}
    ai_solution = ai_dispute_solver(fake_deal, clean_reason)

    await msg.answer(
        f"🚨 <b>ARIZANGIZ QABUL QILINDI! (#{comp_id})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Sotuvchi <b>@{esc_html(seller_tag)}</b> ga rasmiy ariza xabarnomasi yuborildi.\n"
        f"Unga masalani hal qilish uchun <b>5 kun</b> muhlat berildi.\n\n"
        f"{ai_solution['full_message']}",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

    if accused_id:
        try:
            await bot.send_message(
                accused_id,
                f"⚠️ <b>DIQQAT: SIZNING USTINGIZDAN ARIZA TUSHDI! (#{comp_id})</b>\n\n"
                f"{ai_solution['full_message']}"
            )
        except Exception:
            pass

    for a_id in ADMIN_IDS:
        try:
            await bot.send_message(
                a_id,
                f"🚨 <b>YANGI ARIZA (Umumiy): #{comp_id}</b>\n"
                f"Kimdan: @{esc_html(msg.from_user.username or '')} (ID: <code>{msg.from_user.id}</code>)\n"
                f"Kimga: @{esc_html(seller_tag)} (ID: <code>{accused_id or 'nomalum'}</code>)\n\n"
                f"{ai_solution['full_message']}"
            )
        except Exception:
            pass
        try:
            await bot.send_message(
                a_id,
                f"🚨 <b>YANGI ARIZA: #{comp_id}</b>\n"
                f"Kimdan: @{esc_html(msg.from_user.username or '')} (ID: <code>{msg.from_user.id}</code>)\n"
                f"Kimga: @{esc_html(seller_tag)} (ID: <code>{accused_id or 'nomalum'}</code>)\n"
                f"Sabab: <i>{esc_html(clean_reason)}</i>"
            )
        except Exception:
            pass

# ============================ 10. 3-TUGMA: 👥 REFERAL TIZIMI ============================
@router.message(StateFilter("*"), F.text.contains("Referal") | F.text.contains("𝗥𝗲𝗳𝗲𝗿𝗮𝗹"))
async def referral_menu_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    u = db.get_user(uid)
    ref_bal = u["referral_balance"] if u else 0
    ref_reward = db.get_setting("referral_reward_amount", "100")

    text = (
        f"{E('👥')} <b>REFERAL DASTURI VA DAROMAD TIZIMI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Sizning balansingiz:</b> <b>{fmt(ref_bal)} so'm</b>\n\n"
        f"Kerakli yo'nalishni tanlang:\n\n"
        f"1️⃣ <b>{E('👥')} Odam qo'shish (Botga):</b>\n"
        f"Do'stlaringizga shaxsiy referal havolangizni tarqatib, har bir do'stingiz uchun <b>+{fmt(ref_reward)} so'm</b> ishlang.\n\n"
        f"2️⃣ <b>📢 Kanaldan botga odam qo'shish:</b>\n"
        f"O'z Telegram kanalingizga botni admin qilib ulang. Bot har 1 soatda sizning kanalingizga shaxsiy referal havolangiz bilan reklama posti yuborib turadi va kanalingiz a'zolaridan avtomatik daromad olasiz!\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 <i>Davom etish uchun quyidagi bo'limlardan birini tanlang:</i>"
    )
    kb = [
        [InlineKeyboardButton(text="👤 𝗢𝗱𝗮𝗺 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵 (𝗕𝗼𝘁𝗴𝗮)", callback_data="ref_mode_bot")],
        [InlineKeyboardButton(text="📢 𝗞𝗮𝗻𝗮𝗹𝗱𝗮𝗻 𝗯𝗼𝘁𝗴𝗮 𝗼𝗱𝗮𝗺 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵", callback_data="ref_mode_channel")],
        [InlineKeyboardButton(text="💸 𝗣𝘂𝗹𝗻𝗶 𝘆𝗲𝗰𝗵𝗶𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="ref_withdraw")]
    ]
    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "ref_back_main")
async def ref_back_main_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    uid = call.from_user.id
    u = db.get_user(uid)
    ref_bal = u["referral_balance"] if u else 0
    ref_reward = db.get_setting("referral_reward_amount", "100")
    text = (
        f"{E('👥')} <b>REFERAL DASTURI VA DAROMAD TIZIMI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Sizning balansingiz:</b> <b>{fmt(ref_bal)} so'm</b>\n\n"
        f"Kerakli yo'nalishni tanlang:\n\n"
        f"1️⃣ <b>{E('👥')} Odam qo'shish (Botga):</b>\n"
        f"Do'stlaringizga shaxsiy referal havolangizni tarqatib, har bir do'stingiz uchun <b>+{fmt(ref_reward)} so'm</b> ishlang.\n\n"
        f"2️⃣ <b>📢 Kanaldan botga odam qo'shish:</b>\n"
        f"O'z Telegram kanalingizga botni admin qilib ulang. Bot har 1 soatda sizning kanalingizga shaxsiy referal havolangiz bilan reklama posti yuborib turadi va kanalingiz a'zolaridan avtomatik daromad olasiz!\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 <i>Davom etish uchun quyidagi bo'limlardan birini tanlang:</i>"
    )
    kb = [
        [InlineKeyboardButton(text="👤 𝗢𝗱𝗮𝗺 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵 (𝗕𝗼𝘁𝗴𝗮)", callback_data="ref_mode_bot")],
        [InlineKeyboardButton(text="📢 𝗞𝗮𝗻𝗮𝗹𝗱𝗮𝗻 𝗯𝗼𝘁𝗴𝗮 𝗼𝗱𝗮𝗺 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵", callback_data="ref_mode_channel")],
        [InlineKeyboardButton(text="💸 𝗣𝘂𝗹𝗻𝗶 𝘆𝗲𝗰𝗵𝗶𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="ref_withdraw")]
    ]
    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "ref_mode_bot")
async def ref_mode_bot_cb(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    u = db.get_user(uid)
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{uid}"
    ref_reward = db.get_setting("referral_reward_amount", "100")

    today_prefix = datetime.now(TZ).strftime("%Y-%m-%d")
    today_count = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND status='rewarded' AND created_at LIKE ?",
                       (uid, f"{today_prefix}%"), one=True)["c"]
    total_refs = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND status='rewarded'", (uid,), one=True)["c"]
    ref_bal = u["referral_balance"] if u else 0

    text = (
        f"👤 <b>BOTGA DO'STLARNI TAKLIF QILISH TIZIMI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Sizning referal balansingiz:</b> <b>{fmt(ref_bal)} so'm</b>\n"
        f"👥 <b>Jami taklif qilingan do'stlar:</b> <b>{total_refs} ta</b>\n"
        f"📊 <b>Bugun tasdiqlanganlar:</b> <b>{today_count}/20 ta</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>REFERAL DASTURI SHARTLARI:</b>\n"
        f"├ ➕ <b>Har bir do'st uchun:</b> <b>+{fmt(ref_reward)} so'm</b> (kanallarga a'zo bo'lgach va raqam tasdiqlangach)\n"
        f"├ 🛍 <b>Savdo mukofoti:</b> Taklif qilgan do'stingiz kamida <b>20 000 so'm</b>lik savdo qilsa — hisobingizga <b>+1 000 so'm</b> qo'shiladi!\n"
        f"├ ⚠️ <b>Jarima:</b> Do'stingiz kanallardan chiqib ketsa — hisobingizdan <b>-200 so'm</b> ayiriladi (balans manfiy bo'lishi mumkin)!\n"
        f"└ 💳 <b>Minimal yechish summasi:</b> <b>10 000 so'm</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔗 <b>SIZNING SHAXSIY HAVOLANGIZ:</b>\n"
        f"👉 <code>{ref_link}</code>\n"
        f"<i>(Havola ustiga bosing — avtomatik nusxalanadi!)</i>"
    )
    kb = [
        [InlineKeyboardButton(text="📊 𝗠𝗲𝗻𝗶𝗻𝗴 𝗿𝗲𝗳𝗲𝗿𝗮𝗹𝗹𝗮𝗿𝗶𝗺 𝗿𝗼'𝘆𝘅𝗮𝘁𝗶", callback_data="ref_stats")],
        [InlineKeyboardButton(text="💸 𝗣𝘂𝗹𝗻𝗶 𝘆𝗲𝗰𝗵𝗶𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="ref_withdraw")],
        [InlineKeyboardButton(text="🔙 𝗢𝗿𝗾𝗮𝗴𝗮", callback_data="ref_back_main")]
    ]
    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "ref_stats")
async def ref_stats_callback(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    refs = db.q("SELECT * FROM referrals WHERE referrer_id=? ORDER BY created_at DESC LIMIT 10", (uid,))
    if not refs:
        await call.message.answer("Sizda hali referallar mavjud emas.")
        return
    text = "👥 <b>OXIRGI TAKLIF QILINGANLAR:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in refs:
        date_s = (r["created_at"] or "")[:16].replace("T", " ")
        st = "✅ Mukofot berilgan" if r["status"] == "rewarded" else ("⚠️ Jarima" if r["status"] == "penalized" else "⏳ Kutilmoqda")
        text += f"👤 ID: <code>{r['referred_id']}</code> | {st} ({date_s})\n"
    await call.message.answer(text)

@router.callback_query(StateFilter("*"), F.data == "ref_mode_channel")
async def ref_mode_channel_cb(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    u = db.get_user(uid)
    ref_bal = u["referral_balance"] if u else 0
    channels = db.get_user_channels(uid)
    interval_h = db.get_setting("channel_post_interval_hours", "1")
    ref_reward = db.get_setting("referral_reward_amount", "100")

    text = (
        f"📢 <b>KANALDAN BOTGA ODAM QO'SHISH VA PUL ISHLASH</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Siz bu bo'lim orqali o'z kanalingizga botni admin qilib qo'shasiz va kanalingiz havolasini yuborasiz.\n\n"
        f"Biz botimiz orqali <b>har {interval_h} soatda</b> sizning kanalingizga referal havolangiz bilan chiroyli reklama posti yuborib turamiz!\n\n"
        f"💰 <b>DAROMAD VA SHARTLAR:</b>\n"
        f"├ ➕ <b>Har bir a'zo uchun:</b> <b>+{fmt(ref_reward)} so'm</b> (majburiy kanallarga a'zo bo'lgach va raqam tasdiqlangach qo'shiladi)\n"
        f"├ 🛍 <b>Savdo qilganda:</b> Kirgan odam kamida <b>20 000 so'm</b>lik savdo qilsa va botga pul tushsa — sizga <b>+1 000 so'm</b> beriladi (20 000 dan kam savdoga berilmaydi)!\n"
        f"└ ⚠️ <b>Jarima:</b> Agar kirgan a'zo majburiy kanallardan chiqib ketsa — hisobingizdan <b>-200 so'm</b> ayiriladi (balans 0 bo'lsa, -200 bo'lib qoladi)!\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <i>Hozirda ulangan kanallaringiz: <b>{len(channels)} ta</b></i>\n"
        f"💰 <i>Balansingiz: <b>{fmt(ref_bal)} so'm</b></i>\n\n"
        f"👇 <i>Davom etish uchun quyidagi tugmalardan birini tanlang:</i>"
    )
    kb = [
        [InlineKeyboardButton(text="➕ 𝗬𝗮𝗻𝗴𝗶 𝗸𝗮𝗻𝗮𝗹 𝘂𝗹𝗮𝘀𝗵", callback_data="ref_add_channel")],
        [InlineKeyboardButton(text="📊 𝗨𝗹𝗮𝗴𝗮𝗻 𝗸𝗮𝗻𝗮𝗹𝗹𝗮𝗿𝗶𝗺 (𝗦𝘁𝗮𝘁𝗶𝘀𝘁𝗶𝗸𝗮)", callback_data="ref_my_channels")],
        [InlineKeyboardButton(text="💸 𝗣𝘂𝗹𝗻𝗶 𝘆𝗲𝗰𝗵𝗶𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="ref_withdraw")],
        [InlineKeyboardButton(text="🔙 𝗢𝗿𝗾𝗮𝗴𝗮", callback_data="ref_back_main")]
    ]
    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "ref_add_channel")
async def ref_add_channel_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(ConnectChannelFSM.channel_link)
    bot_info = await bot.get_me()
    bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@KafilBot"
    await call.message.answer(
        f"📢 <b>KANALNI BOTGA ADMIN QILIB ULASH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"1. O'z kanalingiz sozlamalariga kiring va <b>{bot_un}</b> botini kanalga <b>ADMINISTRATOR</b> qilib qo'shing hamda <b>barcha huquqlarni (xabar yozish huquqini)</b> yoqing!\n\n"
        f"2. So'ngra kanalingizning havolasini bu yerga yuboring.\n"
        f"<i>(Havola kanalning o'zidan olingan havola ham bo'laveradi, masalan: <code>https://t.me/kanalingiz</code> yoki <code>kanalingiz</code> — @ bilan yozilishi shart emas).</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(ConnectChannelFSM.channel_link)
async def proc_connect_channel(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    raw = msg.text.strip()
    clean_un = re.sub(r"^(https?:\/\/)?(www\.)?t\.me\/", "", raw).split('/')[0].split('?')[0].lstrip('@').strip()

    if raw.startswith("-100") or (raw.startswith("-") and raw[1:].isdigit()):
        target = int(raw)
    elif raw.isdigit():
        target = int(f"-100{raw}")
    else:
        target = f"@{clean_un}"

    try:
        chat = await bot.get_chat(target)
        bot_member = await bot.get_chat_member(chat.id, bot.id)
        if bot_member.status not in ("administrator", "creator"):
            await msg.answer(
                "❌ <b>Bot ushbu kanalda administrator emas!</b>\n\n"
                "Iltimos, avval botni kanalga admin qilib qo'shing va xabar yozish huquqini bering, so'ngra qaytadan havolani yuboring."
            )
            return

        ch_id = str(chat.id)
        ch_title = chat.title or "Mening kanalim"
        ch_un = chat.username or ""
        ch_link = f"https://t.me/{ch_un}" if ch_un else (chat.invite_link or f"https://t.me/{clean_un}")

        db.add_user_channel(msg.from_user.id, ch_id, ch_title, ch_un, ch_link)

        # Kanallarga yuboriladigan bir xil shaxsiy referal havolasi:
        bot_info = await bot.get_me()
        bot_un = bot_info.username or "KafilBot"
        ref_link = f"https://t.me/{bot_un}?start=ref_{msg.from_user.id}"

        post_text = (
            f"🛡 <b>XAVFSIZ VA ISHONCHLI SAVDO (GARANT) BOTI!</b>\n\n"
            f"Ushbu bot orqali begona odamlar bilan har qanday savdolarni (akkaunt, kanal, xizmatlar) "
            f"100% ishonchli va xavfsiz amalga oshirishingiz mumkin!\n\n"
            f"💰 Shuningdek, botga do'stlaringizni taklif qilib, har bir a'zo uchun pul ishlashingiz mumkin.\n\n"
            f"👇 <b>Botni ishga tushirish uchun bosing:</b>\n"
            f"{ref_link}"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Botga kirish va pul ishlash", url=ref_link)]
        ])
        ad_photo = db.get_setting("channel_ad_photo", "")
        try:
            if ad_photo:
                await bot.send_photo(chat.id, photo=ad_photo, caption=post_text, reply_markup=kb)
            else:
                await bot.send_message(chat.id, text=post_text, reply_markup=kb)
            db.update_channel_last_post(ch_id)
        except Exception as exc:
            logger.warning(f"Dastlabki post yuborishda xato: {exc}")

        await state.clear()
        ref_reward_c = db.get_setting("referral_reward_amount", "100")
        await msg.answer(
            f"🎉 <b>KANALINGIZ MUVAFFAQIYATLI ULANDI!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📢 <b>Kanal:</b> {esc_html(ch_title)}\n"
            f"🔗 <b>Havola:</b> {ch_link}\n"
            f"🆔 <b>Kanal ID:</b> <code>{ch_id}</code>\n\n"
            f"✅ Kanalingizga birinchi reklama posti muvaffaqiyatli yuborildi!\n"
            f"⏰ Bot har 1 soatda avtomatik ravishda kanalingizga sizning referal havolangiz bilan post joylab boradi.\n\n"
            f"💰 Kanalingizdan kirgan har bir a'zo uchun +{fmt(ref_reward_c)} so'm, savdo qilganlar uchun esa +1 000 so'mdan hisobingizga qo'shiladi!",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
    except Exception as e:
        logger.warning(f"Kanalni ulashda xato: {e}")
        await msg.answer(
            f"❌ <b>Kanal topilmadi yoki xatolik yuz berdi:</b>\n<i>{esc_html(str(e))}</i>\n\n"
            f"Iltimos, bot kanalga admin qilib qo'shilganini va havola to'g'riligini tekshirib qaytadan yuboring."
        )

@router.callback_query(StateFilter("*"), F.data == "ref_my_channels")
async def ref_my_channels_cb(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    u = db.get_user(uid)
    ref_bal = u["referral_balance"] if u else 0
    channels = db.get_user_channels(uid)
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{uid}"

    today_s = datetime.now(TZ).strftime("%Y-%m-%d")
    total_joined = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=?", (uid,), one=True)["c"]
    total_deals = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND deal_reward_given=1", (uid,), one=True)["c"]
    total_left = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND status='penalized'", (uid,), one=True)["c"]
    today_in = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND created_at LIKE ?", (uid, f"{today_s}%"), one=True)["c"]
    today_out = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND status='penalized' AND updated_at LIKE ?", (uid, f"{today_s}%"), one=True)["c"]
    interval_h = db.get_setting("channel_post_interval_hours", "1")

    text = (
        f"📊 <b>SIZNING ULANGAN KANALLARINGIZ VA STATISTIKA:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Hisobingizdagi balans:</b> <b>{fmt(ref_bal)} so'm</b>\n"
        f"🔗 <b>Umumiy referal havolangiz:</b>\n<code>{ref_link}</code>\n"
        f"⏰ <b>Bot post yuborish oralig'i:</b> Har <b>{interval_h} soatda</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Havola orqali kirganlar (jami):</b> <b>{total_joined} ta</b>\n"
        f"🛍 <b>Savdo qilganlar (20k+):</b> <b>{total_deals} ta</b> (+{fmt(total_deals * 1000)} so'm)\n"
        f"🚫 <b>Chiqib ketganlar (jarima):</b> <b>{total_left} ta</b> (-{fmt(total_left * 200)} so'm)\n"
        f"📥 <b>Bugun kirganlar:</b> <b>{today_in} ta</b>\n"
        f"📤 <b>Bugun chiqib ketganlar:</b> <b>{today_out} ta</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📢 <b>Ulagan kanallaringiz ro'yxati ({len(channels)} ta):</b>\n"
    )
    if not channels:
        text += "<i>Hozircha hech qanday kanal ulamagansiz.</i>\n"
    else:
        for idx, ch in enumerate(channels, 1):
            ch_url = ch["channel_link"] or (f"@{ch['channel_username']}" if ch["channel_username"] else ch["channel_id"])
            text += f"{idx}. <b>{esc_html(ch['channel_title'])}</b> ({ch_url})\n   └ Yuborilgan postlar: <b>{ch['total_posts']} ta</b>\n"

    kb = [
        [InlineKeyboardButton(text="➕ 𝗬𝗮𝗻𝗴𝗶 𝗸𝗮𝗻𝗮𝗹 𝘂𝗹𝗮𝘀𝗵", callback_data="ref_add_channel")],
        [InlineKeyboardButton(text="💸 𝗣𝘂𝗹𝗻𝗶 𝘆𝗲𝗰𝗵𝗶𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="ref_withdraw")],
        [InlineKeyboardButton(text="🔙 𝗢𝗿𝗾𝗮𝗴𝗮", callback_data="ref_mode_channel")]
    ]
    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "ref_withdraw")
async def ref_withdraw_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    u = db.get_user(uid)
    bal = u["referral_balance"] if u else 0

    if bal < 10000:
        await call.message.answer(
            f"⚠️ <b>MABLAG' YETARLI EMAS!</b>\n\n"
            f"Minimal yechish summasi: <b>10 000 so'm</b>.\n"
            f"Sizning balansingiz: <b>{fmt(bal)} so'm</b>.\n\n"
            f"Mablag'ni yechish uchun do'stlaringizni taklif qilib yoki kanalingizni ulab balansingizni 10 000 so'mga yetkazing."
        )
        return

    await state.set_state(WithdrawFSM.amount)
    await call.message.answer(
        f"💸 <b>PUL YECHIB OLISH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Sizning balansingiz: <b>{fmt(bal)} so'm</b>\n\n"
        f"Yechib olmoqchi bo'lgan summani so'mda yozing (Minimal: 10 000 so'm, Ko'pi bilan: {fmt(bal)} so'm):\n"
        f"<i>(Masalan: <code>15000</code>)</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(WithdrawFSM.amount)
async def withdraw_proc_amount(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    digits = re.sub(r"\D", "", msg.text)
    if not digits:
        await msg.answer("Iltimos, summani faqat raqamlarda kiriting (masalan: 15000):")
        return

    amt = int(digits)
    uid = msg.from_user.id
    u = db.get_user(uid)
    bal = u["referral_balance"] if u else 0

    if amt < 10000:
        await msg.answer(f"Minimal yechish summasi <b>10 000 so'm</b>! Iltimos, 10 000 yoki undan katta summa kiriting:")
        return

    if amt > bal:
        await msg.answer(f"Balansingizda mablag' yetarli emas! Sizning balansingiz: <b>{fmt(bal)} so'm</b>. Qaytadan kiriting:")
        return

    await state.update_data(withdraw_amount=amt)
    await state.set_state(WithdrawFSM.anketa)

    await msg.answer(
        f"📋 <b>PUL YECHIB OLISH ANKETASI:</b>\n"
        f"Yechilayotgan summa: <b>{fmt(amt)} so'm</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Quyidagi shablon ustiga bosib nusxalang, karta raqamingiz va ism-familiyangizni to'ldirib yuboring:\n\n"
        f"<code>1. Karta raqam: \n2. Karta egasi: </code>\n\n"
        f"<i>(Namuna: <code>1. Karta raqam: 8600 0000 0000 0000\n2. Karta egasi: ALIYEV VALI</code>)</i>\n\n"
        f"<i>AI ma'lumotlaringizni to'liq tekshirib, so'rovingizni adminga taqdim etadi.</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(WithdrawFSM.anketa)
async def withdraw_proc_anketa(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_card, clean_owner = parse_withdrawal_anketa(msg.text)
    if not is_valid:
        await msg.answer(
            f"{err_msg}\n\n"
            f"Iltimos, ma'lumotlarni to'g'ri to'ldirib qayta yuboring:\n"
            f"<code>1. Karta raqam: 8600 0000 0000 0000\n2. Karta egasi: ISMI FAMILIYASI</code>"
        )
        return

    data = await state.get_data()
    amount = data.get("withdraw_amount", 10000)
    uid = msg.from_user.id
    u = db.get_user(uid)
    if not u or u["referral_balance"] < amount:
        await state.clear()
        await msg.answer("Xatolik: Balans yetarli emas.", reply_markup=main_menu_keyboard(uid))
        return

    db.q("UPDATE users SET referral_balance=referral_balance-? WHERE user_id=?", (amount, uid), commit=True)
    w_id = db.create_withdrawal(uid, amount, clean_card, clean_owner)
    await state.clear()

    await msg.answer(
        f"✅ <b>PUL YECHISH SO'ROVINGIZ ADMINGA YUBORILDI!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 So'rov raqami: <b>#{w_id}</b>\n"
        f"💵 Yechilayotgan summa: <b>{fmt(amount)} so'm</b>\n"
        f"💳 Karta: <code>{format_card(clean_card)}</code>\n"
        f"👤 Egasi: <b>{clean_owner}</b>\n\n"
        f"🛡 Admin tez orada mablag'ni kartangizga o'tkazib beradi va bot sizga xabar yuboradi!",
        reply_markup=main_menu_keyboard(uid)
    )

    admin_id = int(db.get_setting("admin_id", ADMIN_IDS[0]))
    try:
        adm_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ To'landi deb belgilash", callback_data=f"adm_pay_w:{w_id}")]
        ])
        await bot.send_message(
            admin_id,
            f"💸 <b>YANGI PUL YECHISH SO'ROVI: #{w_id}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 Foydalanuvchi: @{esc_html(msg.from_user.username or 'yoq')} (ID: <code>{uid}</code>)\n"
            f"💰 Summa: <b>{fmt(amount)} so'm</b>\n"
            f"💳 Karta: <code>{format_card(clean_card)}</code>\n"
            f"👤 Karta egasi: <b>{clean_owner}</b>",
            reply_markup=adm_kb
        )
    except Exception as exc:
        logger.warning(f"Adminga so'rov yuborishda xato: {exc}")

# ============================ 11. 4-TUGMA: 🤝 YANGI SAVDO OCHISH ============================
@router.message(StateFilter("*"), F.text.contains("Yangi Savdo") | F.text.contains("𝗬𝗮𝗻𝗴𝗶 𝗦𝗮𝘃𝗱𝗼") | F.text.contains("Savdo") | F.text.contains("𝗦𝗮𝘃𝗱𝗼"))
async def create_deal_menu_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id

    # Faol to'lov kutilayotgan bitim bor-yo'qligini tekshirish
    active = db.q("SELECT * FROM deals WHERE buyer_id=? AND status='waiting_payment'", (uid,), one=True)
    if active:
        await msg.answer(
            f"{E('⚠️')} <b>Sizda to'lov kutilayotgan bitim mavjud:</b> <code>#{active['deal_id']}</code>.\n\n"
            f"Avval ushbu bitimni yakunlang yoki bekor qiling:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="❌ 𝗨𝘀𝗵𝗯𝘂 𝗯𝗶𝘁𝗶𝗺𝗻𝗶 𝗯𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵", callback_data=f"cancel_deal:{active['deal_id']}")]
            ])
        )
        return

    text = (
        f"{E('🤝')} <b>YANGI KAFOLATLI SAVDO BOSHQARUVI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Savdo jarayonini qaysi xavfsiz rejimda o'tkazmoqchisiz?\n\n"
        f"1️⃣ <b>{E('👥')} AI YORDAMIDA GURUHDA:</b>\n"
        f"├ Bot va <b>Gemini 2.5 Flash AI</b> qorovuli guruhingizga qo'shiladi;\n"
        f"├ Guruhdagi barcha kelishuvlar, xabarlar va arizalar avtomatik nazorat qilinadi;\n"
        f"└ Nojo'ya so'kinish va firibgarlik harakatlari zudlik bilan bartaraf etiladi.\n\n"
        f"2️⃣ <b>🤖 BOTNING O'ZIDA (MAXFIY CHAT):</b>\n"
        f"├ Savdo to'g'ridan-to'g'ri bot ichidagi xavfsiz shifrlangan chatda o'tkaziladi;\n"
        f"└ Xaridor va sotuvchi to'liq anonim va kafolatlangan holda muloqot qiladi.\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 <b>O'zingizga qulay rejimni tanlang:</b>"
    )
    kb = [
        [InlineKeyboardButton(text="👥 𝗔𝗜 𝘆𝗼𝗿𝗱𝗮𝗺𝗶𝗱𝗮 𝗴𝘂𝗿𝘂𝗵𝗱𝗮", callback_data="deal_mode_group")],
        [InlineKeyboardButton(text="🤖 𝗕𝗼𝘁𝗻𝗶𝗻𝗴 𝗼'𝘇𝗶𝗱𝗮 (𝗠𝗮𝘅𝗳𝗶𝘆 𝗰𝗵𝗮𝘁)", callback_data="deal_mode_bot")]
    ]
    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data.in_(["deal_mode_group", "deal_mode_bot"]))
async def select_deal_mode_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    mode = "group" if call.data == "deal_mode_group" else "bot"
    await state.set_state(CreateDealFSM.title)
    await state.update_data(trade_mode=mode)
    await call.message.answer(
        "📦 <b>Mahsulot yoki xizmat nomini kiriting:</b>\n"
        "<i>(Masalan: Telegram Kanal, PUBG Akkaunt, Python bot kodi yoki dizayn xizmati)</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(CreateDealFSM.title)
async def process_deal_title(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_title = validate_user_input("deal_title", msg.text)
    if not is_valid:
        await msg.answer(err_msg)
        return

    await state.update_data(deal_title=clean_title)
    await state.set_state(CreateDealFSM.seller)
    await msg.answer(
        f"Mahsulot: <b>{esc_html(clean_title)}</b>\n\n"
        f"🛒 <b>Siz xaridorsiz! Sotuvchining @username yoki Telegram ID raqamini kiriting:</b>\n"
        f"<i>(Masalan: @sotuvchi_user yoki 6125160021)</i>"
    )

@router.message(CreateDealFSM.seller)
async def process_deal_seller(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_seller = validate_user_input(
        "seller_username",
        msg.text,
        {"self_username": msg.from_user.username, "self_id": msg.from_user.id}
    )
    if not is_valid:
        await msg.answer(err_msg)
        return

    # Qora ro'yxatdan tekshirish
    banned, reason = db.is_blacklisted(username=clean_seller)
    if banned:
        await msg.answer(
            f"🚫 <b>DIQQAT: @{esc_html(clean_seller)} foydalanuvchisi QORA RO'YXATDA!</b>\n\n"
            f"Sababi: <i>{esc_html(reason)}</i>\n"
            f"Ushbu sotuvchi bilan savdo qilish xavfli va qat'iyan taqiqlanadi!",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
        await state.clear()
        return

    await state.update_data(seller_username=clean_seller)
    await state.set_state(CreateDealFSM.amount)

    buyer = db.get_user(msg.from_user.id)
    b_completed = buyer.get("completed_deals", 0) if buyer else 0
    if b_completed == 0:
        comm_hint = "🎁 <b>Sizning 1-savdongiz uchun komissiya: 0% (MUTLAQO BEPUL!)</b>"
    else:
        comm_mode = db.get_setting("commission_mode", "tiered")
        if comm_mode == "tiered":
            comm_hint = "📊 <b>Pog'onali komissiya:</b> 50k gacha — 5%, 300k gacha — 4%, 300k dan yuqori — 3%"
        else:
            comm_pct = int(db.get_setting("commission_percent", 5))
            comm_hint = f"💼 Komissiya: {comm_pct}%"

    await msg.answer(
        f"Sotuvchi: <b>@{esc_html(clean_seller)}</b> (Xavfsiz ✅)\n\n"
        f"💵 <b>To'lov summasini kiriting (so'mda):</b>\n"
        f"<i>(Eng kam summa: 1 000 so'm, eng ko'p summa: 5 000 000 so'm)</i>\n\n"
        f"ℹ️ {comm_hint}"
    )

@router.message(CreateDealFSM.amount)
async def process_deal_amount(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    is_valid, err_msg, clean_amount = validate_user_input(
        "deal_amount",
        msg.text,
        {"min_limit": 1000, "max_limit": 5000000000}
    )
    if not is_valid:
        await msg.answer(err_msg)
        return

    amount = clean_amount
    uid = msg.from_user.id
    buyer = db.get_user(uid)
    completed_deals = buyer.get("completed_deals", 0) if buyer else 0

    fee_pct, fee, badge_msg = calculate_fee_for_user(amount, completed_deals)

    data = await state.get_data()
    title = data.get("deal_title", "Mahsulot")
    seller_tag = data.get("seller_username", "")

    await state.update_data(
        deal_amount=amount,
        fee=fee,
        fee_pct=fee_pct,
        is_first_deal=(completed_deals == 0)
    )
    await state.set_state(CreateDealFSM.fee_payer)

    half_fee = int(fee / 2)
    payer_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛒 Xaridor to'laydi (100%)", callback_data="deal_fee_payer:buyer")],
        [InlineKeyboardButton(text="💼 Sotuvchi to'laydi (100% — sotuvchi oladigan summadan ayriladi)", callback_data="deal_fee_payer:seller")],
        [InlineKeyboardButton(text="🤝 Teng bo'lishish (50% / 50%)", callback_data="deal_fee_payer:half")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel_fsm")]
    ])

    if completed_deals == 0:
        fee_info_text = (
            f"{E('🎁')} <b>TABRIKLAYMIZ! BU SIZNING 1-SAVDONGIZ!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{E('📦')} <b>Mahsulot:</b> <b>{esc_html(title)}</b>\n"
            f"👤 <b>Sotuvchi:</b> @{esc_html(seller_tag)}\n"
            f"💵 <b>Kelishilgan summa:</b> <b>{fmt(amount)} so'm</b>\n"
            f"{E('🎁')} <b>1-savdongiz uchun komissiya: 0% (MUTLAQO BEPUL!)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Savdoni tasdiqlash va to'lov hisobini ochish uchun quyidagi tugmalardan birini bosing:"
        )
    else:
        fee_info_text = (
            f"💼 <b>KOMISSIYANI KIM TO'LASHINI TANLANG:</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{E('📦')} <b>Mahsulot:</b> <b>{esc_html(title)}</b>\n"
            f"👤 <b>Sotuvchi:</b> @{esc_html(seller_tag)}\n"
            f"💵 <b>Savdo summasi:</b> <b>{fmt(amount)} so'm</b>\n"
            f"{badge_msg}\n"
            f"💼 <b>Umumiy kafil komissiyasi:</b> <b>{fmt(fee)} so'm</b> ({fee_pct}%)\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Kim to'lashini tanlang:\n\n"
            f"• <b>🛒 Xaridor to'laydi (100%):</b>\n"
            f"  └ Xaridor to'laydi: <b>{fmt(amount + fee)} so'm</b> | Sotuvchi oladi: <b>{fmt(amount)} so'm</b>\n\n"
            f"• <b>💼 Sotuvchi to'laydi (100%):</b>\n"
            f"  └ Xaridor to'laydi: <b>{fmt(amount)} so'm</b> | Sotuvchi oladi: <b>{fmt(amount - fee)} so'm</b>\n\n"
            f"• <b>🤝 Teng bo'lishish (50% / 50%):</b>\n"
            f"  └ Xaridor to'laydi: <b>{fmt(amount + half_fee)} so'm</b> | Sotuvchi oladi: <b>{fmt(amount - (fee - half_fee))} so'm</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👇 <i>Davom etish uchun kerakli variantni tanlang:</i>"
        )

    await msg.answer(fee_info_text, reply_markup=payer_kb)

@router.callback_query(CreateDealFSM.fee_payer, F.data.startswith("deal_fee_payer:"))
async def process_deal_fee_payer(call: CallbackQuery, state: FSMContext):
    await call.answer()
    payer = call.data.split(":")[1]
    data = await state.get_data()

    amount = int(data.get("deal_amount", 0))
    fee = int(data.get("fee", 0))
    fee_pct = int(data.get("fee_pct", 0))
    title = data.get("deal_title", "Mahsulot")
    seller_tag = data.get("seller_username", "")
    mode = data.get("trade_mode", "bot")
    uid = call.from_user.id

    if payer == "seller":
        total_to_pay = amount
        net_to_seller = max(0, amount - fee)
        payer_label = "Sotuvchi to'laydi (100%)"
    elif payer == "half":
        half_fee = int(fee / 2)
        total_to_pay = amount + half_fee
        net_to_seller = max(0, amount - (fee - half_fee))
        payer_label = "Teng bo'lishiladi (50% / 50%)"
    else:
        payer = "buyer"
        total_to_pay = amount + fee
        net_to_seller = amount
        payer_label = "Xaridor to'laydi (100%)"

    deal_id = generate_deal_id()
    pay_res = await create_payment_async(total_to_pay, order_id=deal_id, user_id=uid)
    if not pay_res or not pay_res.get("payment_id"):
        await asyncio.sleep(1)
        pay_res = await create_payment_async(total_to_pay, order_id=deal_id, user_id=uid)

    exact_amount = total_to_pay
    payment_id = None
    if pay_res and pay_res.get("payment_id"):
        payment_id = pay_res.get("payment_id")
        exact_amount = int(pay_res.get("amount", total_to_pay))
    else:
        await call.message.edit_text(
            f"{E('⚠️')} <b>To'lov tizimida vaqtinchalik uzilish yuz berdi.</b>\n"
            "Iltimos, 1 daqiqadan so'ng qayta urinib ko'ring yoki administrator bilan bog'laning."
        )
        await state.clear()
        return

    db.create_deal(
        deal_id=deal_id,
        buyer_id=uid,
        buyer_username=call.from_user.username or "",
        seller_username=seller_tag,
        title=title,
        amount=amount,
        fee=fee,
        total_to_pay=exact_amount,
        mode=mode,
        payment_id=payment_id,
        fee_payer=payer
    )

    await state.clear()
    asyncio.create_task(deal_auto_payment_watcher(deal_id))

    card_num = format_card((pay_res and pay_res.get("card_number")) or db.get_setting("card_number", DEFAULT_CARD_NUMBER))
    card_own = db.get_setting("card_owner", DEFAULT_CARD_OWNER)

    if fee == 0:
        fee_line = f"{E('🎁')} <b>0% (1-savdo — MUTLAQO BEPUL!)</b>"
    else:
        fee_line = f"<b>{fmt(fee)} so'm ({fee_pct}%) — {payer_label}</b>"

    payment_card = (
        f"{E('💳')} <b>KAFOLATLI TO'LOV HISOBI OCHILDI! (#{deal_id})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{E('📦')} <b>Mahsulot:</b> <b>{esc_html(title)}</b>\n"
        f"👤 <b>Sotuvchi:</b> @{esc_html(seller_tag)}\n"
        f"💵 <b>Kelishilgan summa:</b> <b>{fmt(amount)} so'm</b>\n"
        f"💼 <b>Komissiya:</b> {fee_line}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{E('💳')} <b>TO'LOV KARTASI:</b>\n"
        f"👉 <code>{card_num}</code>\n"
        f"<i>(Karta ustiga bosing — avtomatik nusxalanadi!)</i>\n"
        f"👤 <b>Qabul qiluvchi:</b> <b>{esc_html(card_own)}</b>\n\n"
        f"💰 <b>O'TKAZILADIGAN ANIQ SUMMA:</b>\n"
        f"👉 <code>{fmt(exact_amount)} so'm</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{E('⚠️')} <b>DIQQAT! JUDA MUHIM:</b>\n"
        f"To'lov avtomatik tasdiqlanishi uchun aynan <b>{fmt(exact_amount)} so'm</b> (tiyinigacha aniq) o'tkazing! Kam yoki ortiq to'lasangiz, tizim to'lovni avtomatik tasdiqlay olmaydi.\n\n"
        f"⚡️ <i>To'lov o'tkazilishi bilanoq bot avtomatik aniqlaydi. Agar o'tmasa, quyidagi «✅ To'lov qildim (Tekshirish)» tugmasini bosing (bot 45 soniya davomida faol tekshiradi).</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )
    kb = []
    if pay_res and pay_res.get("payment_url"):
        kb.append([InlineKeyboardButton(text="💳 Havola orqali to'lash", url=pay_res["payment_url"])])
    kb.append([InlineKeyboardButton(text="✅ To'lov qildim (Tekshirish)", callback_data=f"i_paid:{deal_id}")])
    kb.append([InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"cancel_deal:{deal_id}")])

    await call.message.edit_text(payment_card, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data.startswith("i_paid:"))
async def i_paid_callback_step(call: CallbackQuery, state: FSMContext):
    d_id = call.data.split(":")[1]
    deal = db.get_deal(d_id)
    if not deal:
        await call.answer("⚠️ Bitim topilmadi.", show_alert=True)
        return

    # Agar allaqachon to'langan bo'lsa
    if deal["status"] in ("in_trade", "goods_delivered", "completed", "buyer_statement", "seller_statement", "buyer_confirmed"):
        await call.answer("✅ Ushbu bitim uchun to'lov allaqachon qabul qilingan!", show_alert=True)
        return

    if deal["status"] != "waiting_payment":
        await call.answer("⚠️ Bitim muddati tugagan yoki bekor qilingan.", show_alert=True)
        return

    payment_id = deal.get("payment_id")
    if not payment_id:
        await call.answer("⚠️ To'lov hisob raqami (payment_id) topilmadi.", show_alert=True)
        return

    if d_id in _active_checking_deals:
        await call.answer("⏳ To'lov tekshirilmoqda, 45 soniya kuting...", show_alert=True)
        return

    # 1. Telegram tugmasi qotib qolmasligi uchun DARHOL call.answer() beramiz:
    try:
        await call.answer("🔍 To'lov tekshirilmoqda...", show_alert=False)
    except Exception:
        pass

    _active_checking_deals.add(d_id)
    status_msg = None
    try:
        # 2. Foydalanuvchiga darhol monitoring boshlanganini ko'rsatamiz:
        try:
            status_msg = await call.message.answer(
                f"⏳ <b>TO'LOV TIZIMI TEKSHIRILMOQDA... (#{d_id})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Kartangizdan <b>{fmt(deal['total_to_pay'])} so'm</b> o'tkazilgani qidirilmoqda...\n"
                f"<i>Bank va SMS xabarlari yetib kelishi uchun 45 soniya davomida uzluksiz tekshiriladi. Iltimos, kuting...</i>"
            )
        except Exception:
            status_msg = None

        # 3. Tezkor birinchi tekshiruv (0-soniya)
        chk = await check_payment_status_async(payment_id)
        if chk and chk.get("paid") is True and not chk.get("raw", {}).get("test", False):
            if status_msg:
                try:
                    await status_msg.delete()
                except Exception:
                    pass
            await activate_paid_deal(d_id, edit_call=call, state=state)
            try:
                await call.message.answer(
                    f"🎉 <b>TO'LOVINGIZ QABUL QILINDI! (#{d_id})</b>\n\n"
                    f"To'lov tizimi muvaffaqiyatli tasdiqladi. Mablag' kafil hisobida xavfsiz muzlatildi 🔒."
                )
            except Exception:
                pass
            return

        start_time = time.time()
        is_success = False

        while (time.time() - start_time) < 45:
            await asyncio.sleep(3)
            curr = db.get_deal(d_id)
            if curr and curr["status"] != "waiting_payment":
                is_success = True
                break

            chk = await check_payment_status_async(payment_id)
            if chk and chk.get("paid") is True and not chk.get("raw", {}).get("test", False):
                is_success = True
                break

        if status_msg:
            try:
                await status_msg.delete()
            except Exception:
                pass

        if is_success:
            await activate_paid_deal(d_id, edit_call=call, state=state)
            try:
                await call.message.answer(
                    f"🎉 <b>TO'LOVINGIZ QABUL QILINDI! (#{d_id})</b>\n\n"
                    f"To'lov tizimi muvaffaqiyatli tasdiqladi. Mablag' kafil hisobida xavfsiz muzlatildi 🔒."
                )
            except Exception:
                pass
        else:
            api_status = chk.get("status") if chk else "javob berilmadi"
            exp_in = chk.get("raw", {}).get("expires_in") if chk else None
            time_txt = f"{exp_in} soniya qoldi" if exp_in and exp_in > 0 else "muddati tugagan (5 daqiqa o'tib ketgan)"
            card_show = format_card(db.get_setting("card_number", DEFAULT_CARD_NUMBER))
            await call.message.answer(
                f"❌ <b>45 SONIYA DAVOMIDA TO'LOV ANIQLANMADI! (#{d_id})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 <b>TolovAPI tizimidan olingan ma'lumot:</b>\n"
                f"• <b>Tizim holati:</b> <code>{api_status}</code>\n"
                f"• <b>Kutilayotgan summa:</b> <b>{fmt(deal['total_to_pay'])} so'm</b>\n"
                f"• <b>Hisob muddati:</b> <i>{time_txt}</i>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📌 <b>Nega to'lov tasdiqlanmayapti?</b>\n"
                f"1️⃣ <b>Summa farqi:</b> Kartaga aynan <b>{fmt(deal['total_to_pay'])} so'm</b> o'tkazildimi? (Agar komissiyasiz yoki boshqa summa o'tkazilsa, TolovAPI hisobni bog'lay olmaydi).\n"
                f"2️⃣ <b>5 daqiqalik vaqt:</b> Agar hisob ochilganiga 5 daqiqadan oshgan bo'lsa, TolovAPI hisobni avtomatik bekor qiladi.\n"
                f"3️⃣ <b>Karta:</b> Aynan ko'rsatilgan <code>{card_show}</code> kartasiga o'tkazildimi?\n\n"
                f"<i>💡 Agar pul kartadan yechilgan bo'lsa, birozdan so'ng «🔄 Qayta tekshirish» tugmasini bosing yoki yangi savdo oching.</i>",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🔄 Qayta tekshirish (45 soniya)", callback_data=f"i_paid:{d_id}")],
                    [InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"cancel_deal:{d_id}")]
                ])
            )
    finally:
        _active_checking_deals.discard(d_id)

@router.message(CreateDealFSM.group_link)
async def process_deal_group_link(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    link = msg.text.strip()
    data = await state.get_data()
    deal_id = data["active_deal_id"]
    await state.clear()

    group_code = generate_group_code()
    db.q("UPDATE deals SET group_code=? WHERE deal_id=?", (group_code, deal_id), commit=True)

    await msg.answer(
        f"✅ <b>GURUH SAVDOSI BO'YICHA BIR MARTALIK KODINGIZ TAYYOR:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ Botni o'sha guruhga admin qilib qo'shing.\n"
        f"2️⃣ Guruh chatiga quyidagi maxsus kodni yuboring:\n\n"
        f"👉 <code>{group_code}</code>\n"
        f"<i>(Kod ustiga bosing, avtomatik nusxalanadi!)</i>\n\n"
        f"Kodni yuborganingizdan so'ng, Kafil boti va Gemini AI qorovuli guruhda savdoni nazorat qilishni boshlaydi!",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

# ============================ 12. GURUHDA SAVDO VA AI QOROVUL ============================
def parse_seller_card_submission(text: str, sender_id: int):
    """
    Sotuvchi to'ldirgan karta shablonini tahlil qilish va tekshirish.
    1. Karta raqam: 8600123456789012
    2. Karta raqam egasi: Aliyev Vali
    3. ID raqamingiz: 123456789
    """
    card_match = re.search(r'\b(?:\d[ \-_]*){16}\b', text)
    if not card_match:
        raw_digits = re.sub(r'\D', '', text)
        if len(raw_digits) >= 16:
            card_num = raw_digits[:16]
        else:
            return None, None, None, "❌ <b>16 xonali plastik karta raqami topilmadi yoki to'liq emas!</b>\nIltimos, kartangizni tekshirib qaytadan kiriting."
    else:
        card_num = re.sub(r'\D', '', card_match.group(0))

    if len(card_num) != 16:
        return None, None, None, "❌ <b>Plastik karta raqami aynan 16 ta raqamdan iborat bo'lishi kerak!</b>"

    text_no_card = text.replace(card_match.group(0) if card_match else card_num, "")

    id_match = re.search(r'(?i)(?:id\s*(?:raqam(?:ingiz)?)?)\s*[:\-]?\s*(\d{5,15})', text_no_card)
    id_val = None
    if id_match:
        id_val = int(id_match.group(1))
    else:
        standalone_ids = re.findall(r'\b\d{5,12}\b', text_no_card)
        if standalone_ids:
            id_val = int(standalone_ids[0])

    if not id_val:
        return None, None, None, "❌ <b>Telegram ID raqamingiz kiritilmadi!</b>\nIltimos, o'z Telegram ID raqamingizni kiriting."

    if id_val != sender_id:
        return None, None, None, (
            f"❌ <b>ID raqami mos kelmadi!</b>\n"
            f"Siz kiritgan ID (<code>{id_val}</code>) sizning haqiqiy Telegram ID raqamingizga (<code>{sender_id}</code>) to'g'ri kelmadi.\n"
            f"Iltimos, aynan o'zingizning haqiqiy Telegram ID raqamingizni yozing!"
        )

    # 3. Karta egasi
    owner_match = re.search(r'(?i)(?:karta\s*(?:raqam\s*)?egasi|egasi)\s*[:\-]?\s*([^\n\r]+)', text_no_card)
    owner_name = None
    if owner_match:
        raw_name = owner_match.group(1).strip()
        clean_name = re.sub(r'[^a-zA-Zа-яА-ЯёЁoʻo‘gʻg‘shch\s\.\']', '', raw_name).strip()
        if len(clean_name) >= 3:
            owner_name = clean_name
        else:
            return None, None, None, "❌ <b>Karta egasining Ism va Familiyasi to'liq kiritilmadi!</b>\nIltimos, karta egasining Ism-Familiyasini yozing (Masalan: ALIYEV VALI)."

    if not owner_name:
        lines = [l.strip() for l in text_no_card.splitlines() if l.strip()]
        for line in lines:
            if re.search(r'(?i)(?:id|raqamingiz)', line):
                continue
            clean_l = re.sub(r'^\d+[\.\)]\s*', '', line).strip()
            clean_l = re.sub(r'(?i)(?:karta|raqam|egasi)\s*[:\-]?', '', clean_l).strip()
            clean_l = re.sub(r'[^a-zA-Zа-яА-ЯёЁoʻo‘gʻg‘shch\s\.\']', '', clean_l).strip()
            if len(clean_l) >= 4 and len(clean_l.split()) >= 1:
                owner_name = clean_l
                break

    if not owner_name or len(owner_name) < 3:
        return None, None, None, "❌ <b>Karta egasining Ism va Familiyasi to'liq kiritilmadi!</b>\nIltimos, karta egasining Ism-Familiyasini yozing (Masalan: ALIYEV VALI)."

    return card_num, owner_name.upper(), id_val, None

@router.message(F.chat.type.in_(["group", "supergroup"]))
async def group_trade_moderator(msg: Message):
    chat_id = msg.chat.id
    text = (msg.text or "").strip()

    # Bir martalik kod orqali faollashtirish
    if text.startswith("KAFIL-"):
        code = text.split()[0].upper()
        deal = db.q("SELECT * FROM deals WHERE group_code=? AND status='in_trade'", (code,), one=True)
        if not deal:
            return

        try:
            bot_member = await bot.get_chat_member(chat_id=chat_id, user_id=bot.id)
            if bot_member.status not in ("administrator", "creator"):
                await msg.answer("⚠️ <b>Siz meni ushbu guruhda admin qilmadingiz!</b>\nIltimos, avval menga adminlik huquqini bering.")
                return
        except Exception:
            await msg.answer("⚠️ Bot admin ekanligini tekshirib bo'lmadi.")
            return

        db.q("UPDATE deals SET group_chat_id=?, group_code=NULL WHERE deal_id=?", (chat_id, deal["deal_id"]), commit=True)
        await msg.answer(
            f"🛡 <b>KAFIL BOTI VA GEMINI AI QOROVULI GURUHGA MUVOFIQ ULANDI! (#{deal['deal_id']})</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>Tovar:</b> <b>{esc_html(deal['title'])}</b>\n"
            f"🛒 <b>Xaridor:</b> @{esc_html(deal['buyer_username'])}\n"
            f"💼 <b>Sotuvchi:</b> @{esc_html(deal['seller_username'])}\n"
            f"💰 <b>Kafolatlangan summa:</b> <b>{fmt(deal['amount'])} so'm</b> (Muzlatilgan 🔒)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Savdo boshlaymizmi? Ikkalangiz ham <b>«ha»</b> yoki <b>«tayyorman»</b> deb yozingchi, ikkalangiz ham shu yerdamisiz?"
        )
        return

    # Guruhdagi faol savdoni topish (to'lov amalga oshirilgunga qadar)
    deal = db.q(
        "SELECT * FROM deals WHERE group_chat_id=? AND status IN ('in_trade', 'goods_delivered', 'buyer_statement', 'seller_statement', 'waiting_seller_card', 'completed') AND (admin_payout_status IS NULL OR admin_payout_status != 'paid') ORDER BY created_at DESC",
        (chat_id,),
        one=True
    )
    if not deal:
        return

    # Gemini AI xavfsizlik nazorati (Real-vaqtda chat guardian)
    sender_tag = f"@{msg.from_user.username}" if msg.from_user.username else (msg.from_user.full_name or f"ID {msg.from_user.id}")
    is_alert, alert_type, alert_msg = await ai_chat_guardian(text, {"deal_status": deal["status"], "sender_tag": sender_tag})
    if is_alert:
        await msg.reply(alert_msg)
        if alert_type == "profanity":
            profane_str = deal.get("profane_users") or ""
            profane_list = [x for x in profane_str.split(",") if x]
            if str(msg.from_user.id) not in profane_list:
                profane_list.append(str(msg.from_user.id))
                db.q("UPDATE deals SET profane_users=? WHERE deal_id=?", (",".join(profane_list), deal["deal_id"]), commit=True)

    # Savdoda muammo / nizo yechimi so'ralganda
    if text.startswith("/ai_yechim") or text.startswith("/yordam") or text.startswith("/nizo"):
        ai_res = ai_dispute_solver(deal, text)
        await msg.answer(ai_res["full_message"])
        return

    user_un = (msg.from_user.username or "").lower()
    is_buyer = (msg.from_user.id == deal["buyer_id"] or user_un == (deal["buyer_username"] or "").lower())
    is_seller = (msg.from_user.id == deal["seller_id"] or user_un == (deal["seller_username"] or "").lower())

    if is_seller and not deal["seller_id"]:
        db.q("UPDATE deals SET seller_id=? WHERE deal_id=?", (msg.from_user.id, deal["deal_id"]), commit=True)
        deal["seller_id"] = msg.from_user.id

    # Ikki tomonning tayyorligini tekshirish
    if deal["status"] == "in_trade" and (deal["group_buyer_ready"] == 0 or deal["group_seller_ready"] == 0):
        words = text.lower().split()
        if any(w in words for w in ["ha", "xa", "tayyor", "boshladik", "start"]) or any(p in text.lower() for p in ["ha tayyorman", "tayyorman", "boshlaylik", "shu yerdaman", "ha shu yerdaman"]):
            if is_buyer:
                db.q("UPDATE deals SET group_buyer_ready=1 WHERE deal_id=?", (deal["deal_id"],), commit=True)
            if is_seller:
                db.q("UPDATE deals SET group_seller_ready=1 WHERE deal_id=?", (deal["deal_id"],), commit=True)

            deal = db.get_deal(deal["deal_id"])
            if deal["group_buyer_ready"] == 1 and deal["group_seller_ready"] == 1:
                await msg.answer(
                    f"🔒 <b>To'lov kafolatlangan va kafil hisobida ushlab turilibdi.</b>\n"
                    f"Oluvchi @{esc_html(deal['buyer_username'])} <b>{fmt(deal['amount'])} so'm</b> to'lagan.\n"
                    f"Sotuvchi @{esc_html(deal['seller_username'])}, siz bemalol mahsulotni topshirishingiz mumkin. "
                    f"Men xavfsizligingizni tekshirib turaman."
                )
            else:
                missing = "sotuvchi" if deal["group_buyer_ready"] == 1 else "oluvchi"
                await msg.answer(f"Sizda {missing} tayyorligini bildirmagan, u yozgandagina savdo boshlanadi.")
            return

    sample_buyer_stmt = f"Men {deal['title']}ni to'liq qabul qilib oldim, hech qanday da'voyim yo'q, agar keyinchalik muammo bo'lsa yoki sotuvchi qaytarib olsa, bot javob bermaydi"
    sample_seller_stmt = "Men agar sotilgan narsani qaytarib olsam yoki aldov qilsam, qora ro'yxatga solishingizga roziman va to'liq javobgarlikni bo'ynimga olaman"

    # 1. Mahsulot topshirilgach xaridor tasdig'i ("oldim", "akini oldim", "savdo yakunlandi" va h.k.)
    # DIQQAT: Faqat bitim hali 'in_trade' yoki 'goods_delivered' holatida bo'lsagina arizaga o'tadi!
    if is_buyer and deal["status"] in ("in_trade", "goods_delivered") and any(w in text.lower() for w in [
        "men oldim", "oldim", "tekshirdim", "qabul qildim", "parol to'g'ri", "ishladi",
        "akini oldim", "akkni oldim", "akkauntni oldim", "tovarni oldim", "savdo yakunlandi"
    ]):
        db.q("UPDATE deals SET status='buyer_statement' WHERE deal_id=?", (deal["deal_id"],), commit=True)
        await msg.answer(
            f"✅ <b>Xaridor mahsulot olinganini tasdiqladi!</b>\n\n"
            f"1️⃣ <b>OLUVCHIDAN RASMIY TILXAT-ARIZA:</b>\n"
            f"Xaridor @{esc_html(deal['buyer_username'])}, quyidagi tayyor matn ustiga bosing (nusxalanadi) va yuboring:\n\n"
            f"✍️ <code>{esc_html(sample_buyer_stmt)}</code>"
        )
        return

    # 2. Oluvchi arizasini tekshirish
    if deal["status"] == "buyer_statement" and is_buyer:
        is_valid_stmt, stmt_summary = await verify_statement_with_ai_async(text, "buyer", deal)

        if is_valid_stmt:
            db.q("UPDATE deals SET buyer_statement=?, status='seller_statement' WHERE deal_id=?", (text, deal["deal_id"]), commit=True)
            await msg.answer(
                f"✅ <b>Oluvchi arizasi muvaffaqiyatli qabul qilindi!</b>\n\n"
                f"2️⃣ <b>SOTUVCHIDAN RASMIY KAFOLAT-TILXAT:</b>\n"
                f"Sotuvchi @{esc_html(deal['seller_username'])}, sotilgan mahsulot bo'yicha kafolat arizangizni nusxalab yuboring (ustiga bosing):\n\n"
                f"✍️ <code>{esc_html(sample_seller_stmt)}</code>"
            )
            return
        else:
            await msg.reply(
                f"❌ <b>Arizangiz qabul qilinmadi (Xatolik yoki rad etish aniqlandi)!</b>\n\n"
                f"{stmt_summary}\n\n"
                f"Iltimos, arizani namunadagidek to'g'ri va to'liq qilib qaytadan yozing (ustiga bossangiz nusxalanadi):\n\n"
                f"✍️ <code>{esc_html(sample_buyer_stmt)}</code>"
            )
            return

    # 3. Sotuvchi kafolat arizasini tekshirish
    if deal["status"] == "seller_statement" and is_seller:
        is_valid_stmt, stmt_summary = await verify_statement_with_ai_async(text, "seller", deal)

        if is_valid_stmt:
            db.q("UPDATE deals SET seller_statement=?, status='waiting_seller_card' WHERE deal_id=?", (text, deal["deal_id"]), commit=True)
            db.q("UPDATE users SET completed_deals=completed_deals+1 WHERE user_id=?", (deal["buyer_id"],), commit=True)
            if deal["seller_id"]:
                db.q("UPDATE users SET completed_deals=completed_deals+1 WHERE user_id=?", (deal["seller_id"],), commit=True)

            profane_str = deal.get("profane_users") or ""
            if profane_str:
                for bad_id in profane_str.split(","):
                    if bad_id.strip():
                        u_bad = db.get_user(int(bad_id.strip()))
                        bad_un = u_bad["username"] if u_bad else ""
                        db.add_to_blacklist(
                            user_id=int(bad_id.strip()),
                            username=bad_un,
                            reason=f"Savdo #{deal['deal_id']} chatida so'kingan va qoidalarni buzgan",
                            deal_id=deal["deal_id"],
                            added_by="AI_Chat_Guardian"
                        )
                        try:
                            await post_blacklist_to_proofs_channel(
                                user_id=int(bad_id.strip()),
                                username=bad_un,
                                reason=f"Savdo #{deal['deal_id']} chatida so'kingan va qoidalarni buzgan"
                            )
                        except Exception:
                            pass

            bot_info = await bot.get_me()
            bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

            card_template = (
                "1. Karta raqam: \n"
                "2. Karta raqam egasi: \n"
                f"3. ID raqamingiz: {msg.from_user.id}"
            )

            await msg.answer(
                f"🎉 <b>HAR IKKALA TOMON ARIZALARI QABUL QILINDI!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Sotuvchi @{esc_html(deal['seller_username'])}, kelishilgan <b>{fmt(deal['amount'])} so'm</b> mablag'ni kartangizga qabul qilib olish uchun quyidagi tayyor shablonni to'ldirib yuboring:\n\n"
                f"👇 <b>Ustiga bosing (nusxalanadi), to'ldiring va shu yerga yuboring:</b>\n"
                f"<code>{card_template}</code>\n\n"
                f"📌 <b>Shablonni to'ldirish tartibi:</b>\n"
                f"1. <b>Karta raqam:</b> 16 xonali plastik kartangiz (Uzcard / Humo)\n"
                f"2. <b>Karta raqam egasi:</b> Karta egasining Ism va Familiyasi\n"
                f"3. <b>ID raqamingiz:</b> O'zingizning shaxsiy Telegram ID raqamingiz\n\n"
                f"💡 <i>Telegram ID raqamingizni qayerdan olasiz?</i>\n"
                f"👉 Bizning rasmiy botimiz: {bot_un} ga kirib <b>/start</b> yoki <b>/id</b> buyrug'ini bosing, yoki @userinfobot orqali ID raqamingizni bilib olishingiz mumkin."
            )
            return
        else:
            await msg.reply(
                f"❌ <b>Kafolat arizangiz qabul qilinmadi (Noto'g'ri yozildi)!</b>\n\n"
                f"{stmt_summary}\n\n"
                f"Iltimos, namunadagidek to'g'ri va to'liq qilib qaytadan yozing (ustiga bossangiz nusxalanadi):\n\n"
                f"✍️ <code>{esc_html(sample_seller_stmt)}</code>"
            )
            return

    # 4. Sotuvchi shablonni to'ldirib yuborganda
    if deal["status"] in ("waiting_seller_card", "completed") and is_seller:
        # Karta allaqachon yuborilgan bo'lsa - faqat bir marta yuboriladi, adminga qayta yuborilmaydi
        if deal.get("seller_card"):
            await msg.reply(
                "ℹ️ <b>Sizning to'lov rekvizitlaringiz allaqachon qabul qilingan va adminga yuborilgan!</b>\n"
                "Admin to'lovni o'tkazishi bilan sizga rasmiy to'lov cheki yuboriladi. "
                "Iltimos, qayta yubormang va to'lovni kuting."
            )
            return

        card_num, owner_name, id_val, err = parse_seller_card_submission(text, msg.from_user.id)
        bot_info = await bot.get_me()
        bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

        if err:
            card_template = (
                "1. Karta raqam: \n"
                "2. Karta raqam egasi: \n"
                f"3. ID raqamingiz: {msg.from_user.id}"
            )
            await msg.reply(
                f"{err}\n\n"
                f"👇 <b>Tayyor shablondan foydalaning (ustiga bosib nusxalang):</b>\n"
                f"<code>{card_template}</code>\n\n"
                f"💡 <i>O'z Telegram ID raqamingizni {bot_un} botiga kirib /start yoki /id bosib bilib olishingiz mumkin.</i>"
            )
            return

        # Ma'lumotlar to'liq va to'g'ri bo'lsa - bazaga saqlash
        db.q(
            "UPDATE deals SET seller_card=?, seller_card_owner=?, seller_id=?, status='completed' WHERE deal_id=?",
            (card_num, owner_name, msg.from_user.id, deal["deal_id"]),
            commit=True
        )
        db.q("UPDATE users SET completed_deals=completed_deals+1 WHERE user_id=?", (msg.from_user.id,), commit=True)

        buyer = db.get_user(deal["buyer_id"])
        buyer_deals = buyer["completed_deals"] if buyer else 1
        payout = calculate_payout_details(deal, buyer_deals - 1)

        await msg.answer(
            f"✅ <b>Sizning so'rovingiz adminga yuborildi!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💳 <b>Karta raqam:</b> <code>{format_card(card_num)}</code>\n"
            f"👤 <b>Karta egasi:</b> <b>{esc_html(owner_name)}</b>\n"
            f"🆔 <b>Tasdiqlangan Telegram ID:</b> <code>{msg.from_user.id}</code>\n"
            f"💵 <b>O'tkaziladigan sof summa:</b> <b>{fmt(payout['net_to_seller'])} so'm</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⏳ <b>Tez orada pulingiz kartangizga tushadi!</b>\n\n"
            f"Ungacha siz bizning rasmiy botimizga ({bot_un}) o'tib, <b>/start</b> bosib, majburiy kanallarga obuna bo'lib qo'ysangiz, pul tushgach bot sizga darhol xabar va rasmiy to'lov chekini yuboradi!"
        )

        admin_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Sotuvchiga pul tashlandi", callback_data=f"adm_paid_seller:{deal['deal_id']}")]
        ])

        for a_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    a_id,
                    f"💰 <b>GURUH SAVDOSI YAKUNLANDI! SOTUVCHIGA PUL O'TKAZING:</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Bitim raqami: <b>#{deal['deal_id']}</b>\n"
                    f"Tovar: <b>{esc_html(deal['title'])}</b>\n"
                    f"Xaridor: @{esc_html(deal['buyer_username'])} (ID: <code>{deal['buyer_id']}</code>)\n"
                    f"Sotuvchi: @{esc_html(deal['seller_username'])} (ID: <code>{msg.from_user.id}</code>)\n\n"
                    f"💳 <b>Sotuvchi kartasi:</b> <code>{format_card(card_num)}</code>\n"
                    f"👤 <b>Karta egasi:</b> <b>{esc_html(owner_name)}</b>\n"
                    f"🆔 <b>Telegram ID:</b> <code>{msg.from_user.id}</code>\n\n"
                    f"📊 <b>AI MOLIYAVIY HISOB-KITOBI:</b>\n"
                    f"• Savdo summasi: <b>{fmt(deal['amount'])} so'm</b>\n"
                    f"• Kafil komissiyasi ({payout['fee_pct']}%): <b>{fmt(payout['fee'])} so'm</b>\n"
                    f"• Jami to'langan depozit: <b>{fmt(payout['total_paid'])} so'm</b>\n"
                    f"• 💵 <b>SOTUVCHIGA O'TKAZILADIGAN SUMMA:</b> <code>{fmt(payout['net_to_seller'])} so'm</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Sotuvchi kartasiga pulni tashlab, quyidagi tugmani bosing:",
                    reply_markup=admin_kb
                )
            except Exception as e:
                logger.error(f"Adminga yuborishda xato: {e}")
        return

@router.chat_member()
async def group_member_left_monitor(event: ChatMemberUpdated):
    chat_id = event.chat.id
    deal = db.q("SELECT * FROM deals WHERE group_chat_id=? AND status IN ('in_trade', 'goods_delivered', 'buyer_statement', 'seller_statement')", (chat_id,), one=True)
    if not deal:
        return

    left_user = event.old_chat_member.user
    if event.new_chat_member.status in ("left", "kicked"):
        is_seller = (left_user.id == deal["seller_id"] or (left_user.username or "").lower() == (deal["seller_username"] or "").lower())
        if is_seller:
            kb = [
                [InlineKeyboardButton(text="🚨 Ha, aldamoqchi bo'ldi (Firibgar)", callback_data=f"scam_confirm:{deal['deal_id']}:{left_user.id}")],
                [InlineKeyboardButton(text="Yo'q, adashib chiqdi", callback_data=f"scam_cancel:{deal['deal_id']}")]
            ]
            await bot.send_message(
                chat_id,
                f"🚨 <b>DIQQAT! SOTUVCHI GURUHNI TARK ETDI!</b>\n"
                f"Sotuvchi @{esc_html(left_user.username or str(left_user.id))} guruhdan chiqib ketdi.\n\n"
                f"Xaridor @{esc_html(deal['buyer_username'])}, sotuvchi sizni aldamoqchi bo'ldimi?",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
            )

@router.callback_query(F.data.startswith("scam_confirm:"))
async def scam_confirm_cb(call: CallbackQuery):
    await call.answer()
    parts = call.data.split(":")
    d_id = parts[1]
    seller_uid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    deal = db.get_deal(d_id)
    if not deal:
        return

    db.add_to_blacklist(
        user_id=seller_uid,
        username=deal["seller_username"],
        reason=f"Guruhdagi savdoni tugatmay qochib ketgan (Bitim #{d_id})",
        deal_id=d_id,
        added_by="group_monitor"
    )
    try:
        await post_blacklist_to_proofs_channel(
            user_id=seller_uid,
            username=deal["seller_username"],
            reason=f"Guruhdagi savdoni tugatmay qochib ketgan (Bitim #{d_id})"
        )
    except Exception:
        pass
    now_s = datetime.now(TZ).isoformat()
    db.q("UPDATE deals SET status='dispute', updated_at=? WHERE deal_id=?", (now_s, d_id), commit=True)

    await call.message.edit_text(
        f"🚫 <b>SOTUVCHI QORA RO'YXATGA KIRITILDI VA BOT BLOKLANDI!</b>\n"
        f"Foydalanuvchi: @{esc_html(deal['seller_username'])} (ID: <code>{seller_uid}</code>)\n\n"
        f"Xaridorning puli muzlatilgan va refund qilib qaytarib beriladi."
    )

@router.callback_query(F.data.startswith("scam_cancel:"))
async def scam_cancel_cb(call: CallbackQuery):
    await call.answer("Ogohlantirish bekor qilindi.")
    await call.message.edit_text("ℹ️ Sotuvchi qayta qo'shilishi kutilmoqda.")

# ============================ 13. 5-TUGMA: 🚫 FIRIBGARLAR RO'YXATI ============================
@router.message(StateFilter("*"), F.text.contains("Firibgar") | F.text.contains("𝗙𝗶𝗿𝗶𝗯𝗴𝗮𝗿") | F.text.contains("Mashenik") | F.text.contains("Qora ro'yxat"))
async def blacklist_menu_handler(msg: Message, state: FSMContext):
    await state.clear()
    rows = db.get_all_blacklisted(25)
    if not rows:
        await msg.answer(
            f"{E('🛡')} <b>FIRIBGARLAR VA MASHENNIKLAR RO'YXATI (BLACKLIST):</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{E('✅')} <b>Hozircha tizimda firibgarlar aniqlanmagan!</b>\n\n"
            f"Kafil bot platformasi barcha savdolarni 100% xavfsiz nazorat qiladi. "
            f"Agar kimdir kelishuvni buzsa, tovar bermasa yoki nojo'ya harakat qilsa, uning hisobi bir umrga ushbu ro'yxatga tushadi.",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
        return

    text = f"{E('🚨')} <b>FIRIBGARLAR VA BLOKLANGANLAR RO'YXATI (BLACKLIST):</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        u_tag = f"@{esc_html(r['username'])}" if r["username"] else "mavjud emas"
        uid_tag = f"<code>{r['user_id']}</code>" if r["user_id"] else "nomalum"
        date_str = (r["created_at"] or "")[:10]
        text += (
            f"👤 <b>Foydalanuvchi:</b> <b>{u_tag}</b>\n"
            f"🆔 <b>Telegram ID:</b> {uid_tag}\n"
            f"📝 <b>Qoidabuzarlik sababi:</b> <i>{esc_html(r['reason'])}</i>\n"
            f"📅 <b>Bloklangan sana:</b> <b>{date_str}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
    text += f"\n{E('⚠️')} <b>DIQQAT:</b> <i>Ushbu shaxslar bilan Telegram orqali har qanday savdo qilish qat'iyan xavfli hisoblanadi!</i>"
    await msg.answer(text, reply_markup=main_menu_keyboard(msg.from_user.id))

# ============================ 14. 6-TUGMA: 💾 ZAXIRA NUSXA (BACKUP) ============================
@router.message(StateFilter("*"), F.text.contains("Zaxira") | F.text.contains("𝗭𝗮𝘅𝗶𝗿𝗮") | F.text.contains("Backup") | F.text.contains("𝗕𝗮𝗰𝗸𝘂𝗽"))
async def backup_menu_handler(msg: Message, state: FSMContext):
    await state.clear()
    text = (
        "💾 <b>MA'LUMOTLAR XAVFSIZLIGI VA ZAXIRA (BACKUP)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Siz o'z hisobingizdagi barcha savdolar, arizalar va yozishmalar tarixini <b>JSON formatida</b> xavfsiz yuklab olishingiz "
        "yoki avval saqlangan zaxira faylingizni yuklab tiklashingiz mumkin.\n\n"
        "👇 <b>Quyidagi amallardan birini tanlang:</b>"
    )
    kb = [
        [InlineKeyboardButton(text="📥 𝗭𝗮𝘅𝗶𝗿𝗮 𝗻𝘂𝘀𝘅𝗮𝗻𝗶 𝘆𝘂𝗸𝗹𝗮𝗯 𝗼𝗹𝗶𝘀𝗵", callback_data="backup_download")],
        [InlineKeyboardButton(text="📤 𝗭𝗮𝘅𝗶𝗿𝗮 𝗳𝗮𝘆𝗹𝗶𝗻𝗶 𝘁𝗶𝗸𝗹𝗮𝘀𝗵", callback_data="backup_restore")]
    ]
    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data == "backup_download")
async def backup_download_cb(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    json_bytes = db.export_user_backup_json(uid)
    now_str = datetime.now(TZ).strftime("%Y%m%d_%H%M%S")
    doc = BufferedInputFile(json_bytes, filename=f"kafil_backup_{uid}_{now_str}.json")
    await call.message.answer_document(
        document=doc,
        caption=(
            f"✅ <b>ZAXIRA NUSXANGIZ TAYYOR!</b>\n"
            f"Fayl: <code>kafil_backup_{uid}_{now_str}.json</code>\n\n"
            f"Ushbu fayl orqali botdagi tarixingiz va ma'lumotlaringizni xohlagan vaqtda qayta tiklashingiz mumkin."
        )
    )

@router.callback_query(F.data == "backup_restore")
async def backup_restore_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(BackupFSM.upload_file)
    await call.message.answer(
        "📤 <b>ZAXIRA NUSXANI TIKLASH</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Avvalgi <b>.json</b> kengaytmali zaxira faylingizni shu yerga hujjat (file) sifatida yuboring:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(BackupFSM.upload_file, F.document)
async def process_backup_doc(msg: Message, state: FSMContext):
    doc = msg.document
    if not doc.file_name.endswith(".json"):
        await msg.answer("Iltimos, faqat .json fayl yuboring:")
        return

    file_obj = await bot.get_file(doc.file_id)
    file_bytes = await bot.download_file(file_obj.file_path)
    ok, count = db.import_user_backup_json(msg.from_user.id, file_bytes.read())
    await state.clear()
    if ok:
        await msg.answer(f"✅ <b>Muvaffaqiyatli tiklandi!</b>\n{count} ta bitim qayta yuklandi.", reply_markup=main_menu_keyboard(msg.from_user.id))
    else:
        await msg.answer("❌ Fayl formati yaroqsiz.", reply_markup=main_menu_keyboard(msg.from_user.id))

# ============================ 15. 7-TUGMA: 📑 ARIZALARIM ============================
@router.message(StateFilter("*"), F.text.contains("Arizalarim") | F.text.contains("𝗔𝗿𝗶𝘇𝗮𝗹𝗮𝗿𝗶𝗺") | F.text.contains("Ariza") | F.text.contains("𝗔𝗿𝗶𝘇𝗮"))
async def my_complaints_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    comps = db.q("SELECT * FROM complaints WHERE complainant_id=? ORDER BY created_at DESC LIMIT 10", (uid,))
    if not comps:
        await msg.answer(
            "📑 <b>Sizda hali hech qanday shikoyat yoki arizalar mavjud emas.</b>\n\n"
            "Kafil tizimi barcha savdolarni halol va xavfsiz o'tishini to'liq kafolatlaydi.",
            reply_markup=main_menu_keyboard(uid)
        )
        return

    text = "📑 <b>SIZNING ARIZALARINGIZ VA ULARNING HOLATI:</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    kb = []
    st_map = {
        "pending": "⏳ Ko'rib chiqilmoqda (5 kunlik muhlat)",
        "resolved": "✅ Ijobiy hal qilindi",
        "blacklisted": "🚫 Sotuvchi qora ro'yxatga kiritildi",
        "withdrawn": "↩️ Qaytarib olingan (Bekor)"
    }
    for c in comps:
        st = st_map.get(c["status"], c["status"])
        c_date = (c["created_at"] or "")[:10]
        text += (
            f"🔹 <b>Ariza raqami:</b> <code>#{c['id']}</code> | <b>{st}</b>\n"
            f"├ 👤 <b>Sotuvchi:</b> @{esc_html(c['accused_username'])}\n"
            f"├ 📝 <b>Sababi:</b> <i>{esc_html(c['reason'])}</i>\n"
            f"└ 📅 <b>Sana:</b> <b>{c_date}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        if c["status"] == "pending":
            kb.append([InlineKeyboardButton(text=f"↩️ 𝗔𝗿𝗶𝘇𝗮𝗻𝗶 𝗾𝗮𝘆𝘁𝗮𝗿𝗶𝗯 𝗼𝗹𝗶𝘀𝗵: #{c['id']}", callback_data=f"withdraw_comp:{c['id']}")])

    await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else main_menu_keyboard(uid))

@router.callback_query(F.data.startswith("withdraw_comp:"))
async def withdraw_comp_cb(call: CallbackQuery):
    await call.answer()
    comp_id = int(call.data.split(":")[1])
    comp = db.q("SELECT * FROM complaints WHERE id=?", (comp_id,), one=True)
    if not comp or comp["complainant_id"] != call.from_user.id:
        await call.message.answer("⚠️ Ariza topilmadi.")
        return

    db.q("UPDATE complaints SET status='withdrawn' WHERE id=?", (comp_id,), commit=True)
    await call.message.edit_text(
        f"✅ <b>ARIZA QAYTARIB OLINDI VA BEKOR BO'LDI! (#{comp_id})</b>\n"
        f"Sotuvchi ustidan yuborilgan shikoyat bekor qilindi."
    )
    if comp["accused_id"]:
        try:
            await bot.send_message(
                comp["accused_id"],
                f"ℹ️ @{esc_html(comp['complainant_username'])} sizning ustingizdan berilgan <b>#{comp_id}</b> arizani qaytarib oldi."
            )
        except Exception:
            pass

# ============================ 15b. 📊 ISBOTLAR KANALI ============================
@router.message(StateFilter("*"), F.text.contains("Isbotlar") | F.text.contains("𝗜𝘀𝗯𝗼𝘁𝗹𝗮𝗿"))
async def proofs_channel_btn_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    ch_link = db.get_setting("proofs_channel_link", "")
    ch_id = db.get_setting("proofs_channel_id", "")
    ch_title = db.get_setting("proofs_channel_title", "Rasmiy Isbotlar Kanali")

    if ch_link:
        kb = [[InlineKeyboardButton(text="📢 𝗜𝘀𝗯𝗼𝘁𝗹𝗮𝗿 𝗸𝗮𝗻𝗮𝗹𝗶𝗴𝗮 𝗼'𝘁𝗶𝘀𝗵", url=ch_link)]]
        text = (
            f"📊 <b>KAFOLAT VA TO'LOV ISBOTLARI KANALI</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡 Ushbu kanalda bizning kafil tizimimiz orqali muvaffaqiyatli yakunlangan barcha "
            f"savdolarning rasmiy to'lov cheklari (karta raqamlari yashirilgan holda) va aniq sanasi joylab boriladi!\n\n"
            f"🚫 Shuningdek, qoidabuzar va firibgar shaxslar haqidagi ogohlantirishlar ham e'lon qilinadi.\n\n"
            f"👇 <i>Kanalga kirish uchun quyidagi tugmani bosing:</i>"
        )
        await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    else:
        text = (
            f"📊 <b>KAFOLAT VA TO'LOV ISBOTLARI KANALI</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡 Ushbu kanalda barcha muvaffaqiyatli o'tkazilgan to'lov cheklari va firibgarlar ro'yxati e'lon qilib boriladi.\n\n"
            f"ℹ️ <i>Hozirda isbotlar kanali administrator tomonidan sozlanmoqda. Tez orada kanal havolasi bu yerda faollashadi!</i>"
        )
        await msg.answer(text, reply_markup=main_menu_keyboard(uid))

# ============================ 16. 8-TUGMA: 👑 ADMIN PANEL ============================
@router.message(StateFilter("*"), Command("id"))
async def get_my_id_cmd(msg: Message):
    uid = msg.from_user.id
    await msg.answer(f"🆔 <b>Sizning Telegram ID raqamingiz:</b> <code>{uid}</code>\n<i>(Nusxalash uchun ID ustiga bosing)</i>")

@router.message(StateFilter("*"), Command("admin"))
@router.message(StateFilter("*"), F.text.lower().contains("admin") | F.text.contains("𝗔𝗱𝗺𝗶𝗻"))
async def admin_panel_handler(msg: Message, state: FSMContext):
    await state.clear()
    uid = msg.from_user.id
    # Faqat va faqat haqiqiy bot adminlariga ruxsat beriladi
    if not is_admin(uid):
        return

    total_u = db.q("SELECT COUNT(*) c FROM users", one=True)["c"]
    total_d = db.q("SELECT COUNT(*) c FROM deals", one=True)["c"]
    black_c = db.q("SELECT COUNT(*) c FROM blacklist", one=True)["c"]
    pend_w = db.q("SELECT COUNT(*) c FROM withdrawals WHERE status='pending'", one=True)["c"]

    card = db.get_setting("card_number", DEFAULT_CARD_NUMBER)
    owner = db.get_setting("card_owner", DEFAULT_CARD_OWNER)
    comm_mode = db.get_setting("commission_mode", "tiered")
    comm_val = db.get_setting("commission_percent", "5")
    comm_display = "Pog'onali (5%/4%/3% - Aqlli)" if comm_mode == "tiered" else f"{comm_val}% (Qat'iy)"
    ref_reward = db.get_setting("referral_reward_amount", "100")

    admin_u = db.get_setting("admin_username", "")
    admin_id_s = db.get_setting("admin_id", "")
    if admin_u:
        admin_display = f"@{admin_u.lstrip('@')}"
    elif admin_id_s:
        admin_display = f"ID: {admin_id_s}"
    else:
        admin_display = f"ID: {ADMIN_IDS[0]}"

    proofs_ch = db.get_setting("proofs_channel_link", "") or db.get_setting("proofs_channel_id", "")
    proofs_display = f"<a href='{proofs_ch}'>Ulangan</a>" if proofs_ch.startswith("http") else (f"@{proofs_ch.lstrip('@')}" if proofs_ch.startswith("@") else (proofs_ch if proofs_ch else "Ulanmagan"))

    admin_anim_emoji = E('👑')

    total_uc = db.q("SELECT COUNT(*) c FROM user_channels WHERE is_active=1", one=True)["c"]
    total_uc_users = db.q("SELECT COUNT(*) c FROM referrals WHERE source_channel_id IS NOT NULL", one=True)["c"]

    text = (
        f"{admin_anim_emoji} <b>BOSH ADMIN BOSHQARUV MARKAZI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Hozirgi Admin user:</b> <b>{admin_display}</b>\n"
        f"📢 <b>Isbotlar kanali:</b> <b>{proofs_display}</b>\n\n"
        f"📊 <b>TIZIMNING UMUMIY STATISTIKASI:</b>\n"
        f"├ {E('👥')} <b>Foydalanuvchilar:</b> <b>{total_u} ta</b>\n"
        f"├ 📢 <b>Ulangan kanallar:</b> <b>{total_uc} ta</b>\n"
        f"├ {E('👥')} <b>Kanallardan kirganlar:</b> <b>{total_uc_users} ta</b>\n"
        f"├ {E('📦')} <b>Jami amalga oshgan bitimlar:</b> <b>{total_d} ta</b>\n"
        f"├ {E('🚨')} <b>Bloklangan firibgarlar:</b> <b>{black_c} ta</b>\n"
        f"└ {E('💸')} <b>Kutilayotgan pul yechishlar:</b> <b>{pend_w} ta</b>\n\n"
        f"💳 <b>MOLIYAVIY SOZLAMALAR:</b>\n"
        f"├ {E('💳')} <b>Kafil to'lov kartasi:</b> <code>{format_card(card)}</code>\n"
        f"├ 👤 <b>Karta egasi:</b> <b>{owner}</b>\n"
        f"├ 💼 <b>Kafil komissiyasi:</b> <b>{comm_display}</b>\n"
        f"└ {E('🎁')} <b>Referal mukofoti:</b> <b>{fmt(ref_reward)} so'm</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚙️ <b>Kerakli boshqaruv bo'limini tanlang:</b>"
    )
    kb = [
        [InlineKeyboardButton(text="📦 𝗦𝗮𝘃𝗱𝗼𝗹𝗮𝗿 𝗺𝗼𝗻𝗶𝘁𝗼𝗿𝗶𝗻𝗴𝗶", callback_data="adm_view_deals"),
         InlineKeyboardButton(text="🚫 𝗙𝗶𝗿𝗶𝗯𝗴𝗮𝗿𝗹𝗮𝗿 𝗯𝗼𝘀𝗵𝗾𝗮𝗿𝘂𝘃𝗶", callback_data="adm_view_scammers")],
        [InlineKeyboardButton(text="📢 𝗫𝗮𝗯𝗮𝗿 𝘁𝗮𝗿𝗾𝗮𝘁𝗶𝘀𝗵", callback_data="adm_broadcast"),
         InlineKeyboardButton(text="📢 𝗠𝗮𝗷𝗯𝘂𝗿𝗶𝘆 𝗸𝗮𝗻𝗮𝗹𝗹𝗮𝗿", callback_data="adm_channels")],
        [InlineKeyboardButton(text="🖼 𝗥𝗲𝗸𝗹𝗮𝗺𝗮 𝗿𝗮𝘀𝗺𝗶", callback_data="adm_edit_ad_photo"),
         InlineKeyboardButton(text="📢 𝗨𝗹𝗮𝗻𝗴𝗮𝗻 𝗸𝗮𝗻𝗮𝗹𝗹𝗮𝗿", callback_data="adm_view_user_channels")],
        [InlineKeyboardButton(text="📊 𝗔𝗜 𝗧𝗮𝗵𝗹𝗶𝗹𝗶𝘆 𝗵𝗶𝘀𝗼𝗯𝗼𝘁", callback_data="adm_ai_chat"),
         InlineKeyboardButton(text="💸 𝗥𝗲𝗳𝗲𝗿𝗮𝗹 𝘀𝗼'𝗿𝗼𝘃𝗹𝗮𝗿𝗶", callback_data="adm_withdrawals")],
        [InlineKeyboardButton(text="💳 𝗞𝗮𝗿𝘁𝗮 𝘀𝗼𝘇𝗹𝗮𝘀𝗵", callback_data="adm_edit_card"),
         InlineKeyboardButton(text="💼 𝗞𝗼𝗺𝗶𝘀𝘀𝗶𝘆𝗮 𝘀𝗼𝘇𝗹𝗮𝘀𝗵", callback_data="adm_edit_pct")],
        [InlineKeyboardButton(text="🎁 𝗥𝗲𝗳𝗲𝗿𝗮𝗹 𝘀𝘂𝗺𝗺𝗮𝘀𝗶", callback_data="adm_edit_ref_reward"),
         InlineKeyboardButton(text="📢 𝗜𝘀𝗯𝗼𝘁𝗹𝗮𝗿 𝗸𝗮𝗻𝗮𝗹𝗶", callback_data="adm_edit_proofs_channel")],
        [InlineKeyboardButton(text="👤 𝗔𝗱𝗺𝗶𝗻 𝘂𝘀𝗲𝗿 𝗮𝗹𝗺𝗮𝘀𝗵𝘁𝗶𝗿𝗶𝘀𝗵", callback_data="adm_edit_admin_user"),
         InlineKeyboardButton(text="🎭 𝗘𝗺𝗼𝗷𝗶𝗹𝗮𝗿 (𝗜𝗸𝗼𝗻𝗸𝗮𝗹𝗮𝗿)", callback_data="adm_emojis_menu")],
        [InlineKeyboardButton(text="📥 𝗧𝗼'𝗹𝗶𝗾 𝗭𝗮𝘅𝗶𝗿𝗮 (𝗬𝘂𝗸𝗹𝗮𝗯 𝗼𝗹𝗶𝘀𝗵)", callback_data="adm_full_backup_dl"),
         InlineKeyboardButton(text="📤 𝗧𝗼'𝗹𝗶𝗾 𝗭𝗮𝘅𝗶𝗿𝗮𝗻𝗶 𝗧𝗶𝗸𝗹𝗮𝘀𝗵", callback_data="adm_full_backup_ul")]
    ]
    admin_video_id = "BAACAgEAAxkBAAEwpF1q_d4QPpxhtyv6sMqMKTNYM-9vKQAC8AQAApD_uUVGP4KdaHkpDz0E"
    try:
        await msg.answer_video(
            video=admin_video_id,
            caption=text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
        )
    except Exception as e:
        logger.warning(f"Admin panel video yuborishda xato: {e}")
        await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "adm_view_deals")
async def adm_view_deals_cb(call: CallbackQuery):
    await call.answer()
    deals = db.q("SELECT * FROM deals ORDER BY updated_at DESC LIMIT 10")
    if not deals:
        await call.message.answer("Savdolar mavjud emas.")
        return
    text = "📦 <b>OXIRGI SAVDOLAR:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for d in deals:
        text += f"🆔 <b>#{d['deal_id']}</b> | {d['status']} | <b>{fmt(d['amount'])} so'm</b>\n"
    await call.message.answer(text)

@router.callback_query(StateFilter("*"), F.data == "adm_view_scammers")
async def adm_view_scammers_cb(call: CallbackQuery):
    await call.answer()
    kb = [
        [InlineKeyboardButton(text="➕ 𝗙𝗶𝗿𝗶𝗯𝗴𝗮𝗿 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵", callback_data="adm_add_scammer")],
        [InlineKeyboardButton(text="📋 𝗥𝗼'𝘆𝘅𝗮𝘁𝗻𝗶 𝗸𝗼'𝗿𝗶𝘀𝗵", callback_data="adm_list_scammers")]
    ]
    await call.message.answer("🚫 <b>Firibgarlar boshqaruvi:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(F.data == "adm_add_scammer")
async def adm_add_scammer_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(AdminFSM.add_black_user)
    await call.message.answer("Bloklanadigan shaxsning Telegram ID yoki @username'ini kiriting:")

@router.message(AdminFSM.add_black_user)
async def adm_proc_scammer_user(msg: Message, state: FSMContext):
    val = msg.text.strip().lstrip("@")
    await state.update_data(black_target=val)
    await state.set_state(AdminFSM.add_black_reason)
    await msg.answer("Bloklash sababini kiriting:")

@router.message(AdminFSM.add_black_reason)
async def adm_proc_scammer_reason(msg: Message, state: FSMContext):
    reason = msg.text.strip()
    data = await state.get_data()
    target = data["black_target"]
    await state.clear()

    uid = int(target) if target.isdigit() else None
    un = target if not target.isdigit() else ""
    db.add_to_blacklist(user_id=uid, username=un, reason=reason, added_by="admin")
    try:
        await post_blacklist_to_proofs_channel(user_id=uid, username=un, reason=reason)
    except Exception:
        pass
    await msg.answer(f"✅ <b>{target}</b> qora ro'yxatga qo'shildi va bloklandi.")

@router.callback_query(F.data == "adm_list_scammers")
async def adm_list_scammers_cb(call: CallbackQuery):
    await call.answer()
    rows = db.get_all_blacklisted(20)
    if not rows:
        await call.message.answer("Qora ro'yxat bo'sh.")
        return
    text = "🚫 <b>QORA RO'YXAT:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        text += f"ID: <code>{r['user_id']}</code> | @{r['username']} | <i>{r['reason']}</i>\n"
    await call.message.answer(text)

@router.callback_query(StateFilter("*"), F.data == "adm_broadcast")
async def adm_broadcast_start(call: CallbackQuery):
    await call.answer()
    kb = [
        [InlineKeyboardButton(text="👥 Foydalanuvchilarga xabar tarqatish", callback_data="adm_bc_users")],
        [InlineKeyboardButton(text="📢 Ulangan kanallarga xabar tarqatish", callback_data="adm_bc_channels")]
    ]
    await call.message.answer(
        "📢 <b>XABAR TARQATISH YO'NALISHINI TANLANG:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Qayerga xabar tarqatmoqchisiz?\n\n"
        "👥 <b>Foydalanuvchilarga:</b> Botning barcha a'zolariga yuborish.\n"
        "📢 <b>Ulangan kanallarga:</b> Foydalanuvchilar botga ulagan barcha kanallarga yuborish.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )

@router.callback_query(F.data == "adm_bc_users")
async def adm_bc_users_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(AdminFSM.broadcast)
    await call.message.answer(
        "👥 <b>Barcha bot foydalanuvchilariga</b> yuboriladigan xabarni (matn, rasm yoki post) yuboring:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.callback_query(F.data == "adm_bc_channels")
async def adm_bc_channels_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(AdminFSM.broadcast_channels)
    active_ch = db.get_active_user_channels()
    await call.message.answer(
        f"📢 <b>Barcha ulangan kanallarga ({len(active_ch)} ta)</b> yuboriladigan xabarni (matn, rasm yoki post) yuboring:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(AdminFSM.broadcast)
async def adm_proc_broadcast(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    users = db.q("SELECT user_id FROM users")
    await state.clear()
    sent, failed = 0, 0
    prog = await msg.answer(f"Foydalanuvchilarga yuborilmoqda... 0/{len(users)}")
    for u in users:
        try:
            await msg.copy_to(chat_id=u["user_id"])
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1
    await prog.edit_text(f"✅ Foydalanuvchilarga tarqatish yakunlandi!\nYetkazildi: {sent} ta\nYetib bormadi: {failed} ta")

@router.message(AdminFSM.broadcast_channels)
async def adm_proc_broadcast_channels(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    channels = db.get_active_user_channels()
    await state.clear()
    sent, failed = 0, 0
    prog = await msg.answer(f"Kanallarga yuborilmoqda... 0/{len(channels)}")
    for ch in channels:
        try:
            cid = int(ch["channel_id"]) if str(ch["channel_id"]).lstrip("-").isdigit() else ch["channel_id"]
            await msg.copy_to(chat_id=cid)
            sent += 1
            await asyncio.sleep(0.1)
        except Exception as e:
            failed += 1
            logger.warning(f"Kanalga broadcast xatosi ({ch['channel_id']}): {e}")
    await prog.edit_text(f"✅ Kanallarga tarqatish yakunlandi!\nYetkazildi: {sent} ta\nYetib bormadi: {failed} ta")

@router.callback_query(StateFilter("*"), F.data == "adm_edit_ad_photo")
async def adm_edit_ad_photo_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminFSM.change_ad_photo)
    curr_ph = db.get_setting("channel_ad_photo", "")
    st_text = "O'rnatilgan" if curr_ph else "O'rnatilmagan"
    await call.message.answer(
        f"🖼 <b>KANALLAR UCHUN REKLAMA RASMINI SOZLASH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi holat: <b>{st_text}</b>\n\n"
        f"Bot ulangan kanallarga har 1 soatda yuboradigan reklama rasmini yuboring (rasm formatida):\n\n"
        f"<i>(Agar rasmni o'chirmoqchi bo'lsangiz, 'ochirish' deb yozing)</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(AdminFSM.change_ad_photo)
async def adm_proc_change_ad_photo(msg: Message, state: FSMContext):
    if any(w in (msg.text or "").lower() for w in ["bekor", "cancel"]) or (msg.text and msg.text.startswith("❌")):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    if msg.text and "ochirish" in msg.text.lower():
        db.set_setting("channel_ad_photo", "")
        await state.clear()
        await msg.answer("✅ Reklama rasmi o'chirildi (postlar faqat matn bilan chiqadi).", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    if not msg.photo:
        await msg.answer("Iltimos, rasm formatida yuboring yoki '❌ Bekor qilish'ni bosing:")
        return

    photo_id = msg.photo[-1].file_id
    db.set_setting("channel_ad_photo", photo_id)
    await state.clear()
    await msg.answer("✅ Reklama rasmi muvaffaqiyatli saqlandi! Endi barcha kanallarga ushbu rasm bilan xabar yuboriladi.", reply_markup=main_menu_keyboard(msg.from_user.id))

@router.callback_query(StateFilter("*"), F.data == "adm_view_user_channels")
async def adm_view_user_channels_cb(call: CallbackQuery):
    await call.answer()
    channels = db.q("""
    SELECT uc.*, u.username, u.full_name 
    FROM user_channels uc 
    LEFT JOIN users u ON uc.user_id = u.user_id 
    WHERE uc.is_active = 1 
    ORDER BY uc.id DESC LIMIT 20
    """)
    if not channels:
        await call.message.answer("Hozircha foydalanuvchilar tomonidan ulangan kanallar mavjud emas.")
        return

    text = "📢 <b>FOYDALANUVCHILAR ULAGAN KANALLAR:</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    for ch in channels:
        u_tag = f"@{ch['username']}" if ch['username'] else f"ID {ch['user_id']}"
        joined_c = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=?", (ch["user_id"],), one=True)["c"]
        deals_c = db.q("SELECT COUNT(*) c FROM referrals WHERE referrer_id=? AND deal_reward_given=1", (ch["user_id"],), one=True)["c"]
        text += (
            f"🔹 <b>{esc_html(ch['channel_title'])}</b>\n"
            f"├ 👤 Egasi: {u_tag}\n"
            f"├ 🔗 Havola: {ch['channel_link'] or ch['channel_id']}\n"
            f"├ 👥 Kirganlar: <b>{joined_c} ta</b> | Savdo qilganlar: <b>{deals_c} ta</b>\n"
            f"└ 📨 Yuborilgan postlar: <b>{ch['total_posts']} ta</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
    await call.message.answer(text)

@router.callback_query(StateFilter("*"), F.data == "adm_channels")
async def adm_channels_menu(call: CallbackQuery):
    await call.answer()
    channels = db.q("SELECT * FROM mandatory_channels")
    text = (
        "📢 <b>MAJBURIY OBUNA KANALLARI SOZLAMASI:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Foydalanuvchilar ushbu kanallarga obuna bo'lmaguncha bot ishlamaydi!\n\n"
    )
    kb = []
    for c in channels:
        text += f"• <b>{esc_html(c['channel_title'])}</b> (<code>{c['channel_id']}</code>) — <a href=\"{c['invite_link']}\">Havola</a>\n"
        kb.append([InlineKeyboardButton(text=f"❌ O'chirish: {c['channel_title'][:20]}", callback_data=f"adm_del_ch:{c['id']}")])

    if not channels:
        text += "<i>Hozircha majburiy kanallar belgilanmagan (Bot erkin ishlaydi).</i>\n"

    kb.append([InlineKeyboardButton(text="➕ 𝗬𝗮𝗻𝗴𝗶 𝗸𝗮𝗻𝗮𝗹 𝗾𝗼'𝘀𝗵𝗶𝘀𝗵", callback_data="adm_add_ch")])
    if channels:
        kb.append([InlineKeyboardButton(text="🗑 𝗕𝗮𝗿𝗰𝗵𝗮 𝗸𝗮𝗻𝗮𝗹𝗹𝗮𝗿𝗻𝗶 𝘁𝗼𝘇𝗮𝗹𝗮𝘀𝗵", callback_data="adm_clear_ch")])

    await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), disable_web_page_preview=True)

@router.callback_query(F.data.startswith("adm_del_ch:"))
async def adm_del_ch_single(call: CallbackQuery):
    await call.answer("Kanal o'chirildi.")
    ch_id = call.data.split(":")[1]
    db.q("DELETE FROM mandatory_channels WHERE id=?", (ch_id,), commit=True)
    await adm_channels_menu(call)

@router.callback_query(F.data == "adm_clear_ch")
async def adm_clear_ch_cb(call: CallbackQuery):
    await call.answer()
    db.q("DELETE FROM mandatory_channels", commit=True)
    await call.message.answer("Barcha majburiy kanallar o'chirildi.")
    await adm_channels_menu(call)

@router.callback_query(F.data == "adm_add_ch")
async def adm_add_ch_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(AdminFSM.add_channel_id)
    await call.message.answer(
        "📢 <b>Kanal qo'shish:</b>\n\n"
        "Kanalning @username'ini (masalan: <code>@mening_kanalim</code>) yoki ID raqamini (<code>-100...</code>) yuboring:\n\n"
        "<i>⚠️ DIQQAT: Bot ushbu kanalda admin bo'lishi shart, aks holda a'zolarni tekshira olmaydi!</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ 𝗕𝗲𝗸𝗼𝗿 𝗾𝗶𝗹𝗶𝘀𝗵")]], resize_keyboard=True)
    )

@router.message(AdminFSM.add_channel_id)
async def adm_proc_ch_id(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    raw = msg.text.strip()
    clean = re.sub(r"^(https?:\/\/)?(www\.)?t\.me\/", "", raw, flags=re.IGNORECASE).strip()
    clean = clean.split("/")[0].split("?")[0].strip()

    if clean.lstrip("-").isdigit():
        target_chat = int(clean)
    elif clean.startswith("@"):
        target_chat = clean
    else:
        target_chat = f"@{clean}"

    ch_title = ""
    ch_link = ""
    cid = str(target_chat)

    try:
        chat = await bot.get_chat(target_chat)
        ch_title = chat.title or str(target_chat)
        if chat.username:
            ch_link = f"https://t.me/{chat.username}"
        elif chat.invite_link:
            ch_link = chat.invite_link
        else:
            try:
                ch_link = await bot.export_chat_invite_link(chat.id)
            except Exception:
                ch_link = f"https://t.me/{clean.lstrip('@')}"
        cid = str(chat.id)

        member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
        if member.status not in ("administrator", "creator"):
            await msg.answer(
                "⚠️ <b>DIQQAT: Bot ushbu kanalda admin emas!</b>\n"
                "Iltimos, avval botni kanalingizga admin qiling va qaytadan username yoki ID yuboring:"
            )
            return
    except Exception as e:
        logger.warning(f"Kanalni aniqlashda xato ({target_chat}): {e}")
        await msg.answer(
            f"⚠️ <b>Kanal topilmadi yoki bot admin emas!</b>\n"
            f"Xatolik: <i>{esc_html(str(e))}</i>\n\n"
            f"1. Botni avval kanalingizga <b>ADMIN</b> qilib qo'shing.\n"
            f"2. Kanalning to'g'ri @username'ini (masalan: <code>@mening_kanalim</code>) yuboring."
        )
        return

    await state.update_data(ch_id=cid, ch_title=ch_title, ch_link=ch_link)
    db.q("INSERT INTO mandatory_channels (channel_id, channel_title, invite_link) VALUES (?, ?, ?)",
         (cid, ch_title, ch_link), commit=True)
    await state.clear()
    await msg.answer(
        f"✅ <b>Kanal muvaffaqiyatli qo'shildi!</b>\n\n"
        f"📢 Nomi: <b>{esc_html(ch_title)}</b>\n"
        f"🆔 ID: <code>{cid}</code>\n"
        f"🔗 Link: {ch_link}\n\n"
        f"<i>Endi ushbu kanalga obuna bo'lmagan foydalanuvchilar botdan foydalana olmaydi.</i>",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

@router.message(AdminFSM.add_channel_title)
async def adm_proc_ch_title(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return
    title = msg.text.strip()
    await state.update_data(ch_title=title)
    await state.set_state(AdminFSM.add_channel_link)
    await msg.answer("Kanalga taklif havolasini (link) kiriting:")

@router.message(AdminFSM.add_channel_link)
async def adm_proc_ch_link(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return
    link = msg.text.strip()
    data = await state.get_data()
    await state.clear()
    db.q("INSERT INTO mandatory_channels (channel_id, channel_title, invite_link) VALUES (?, ?, ?)",
         (data["ch_id"], data["ch_title"], link), commit=True)
    await msg.answer(
        f"✅ <b>Kanal muvaffaqiyatli qo'shildi:</b> <b>{data['ch_title']}</b>\n"
        f"<i>Ushbu kanalga obuna bo'lmagan foydalanuvchilar uchun bot ishlamaydi.</i>",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

# ============================ SOTUVCHIGA PUL TO'LASHNI TASDIQLASH (ADMIN) ============================
@router.callback_query(F.data.startswith("adm_paid_seller:"))
async def adm_paid_seller_cb(call: CallbackQuery):
    await call.answer("To'lov tasdiqlanmoqda...")
    d_id = call.data.split(":")[1]
    deal = db.get_deal(d_id)
    if not deal:
        await call.message.answer("Bitim topilmadi.")
        return

    now_dt = datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    db.q("UPDATE deals SET admin_payout_status='paid', status='completed', updated_at=? WHERE deal_id=?", (now_str, d_id), commit=True)

    bot_info = await bot.get_me()
    bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

    card_f = format_card(deal["seller_card"] or "")
    amt_f = fmt(deal["amount"])
    owner_name = deal.get("seller_card_owner") or "Sotuvchi"
    seller_uid = deal.get("seller_id")

    # Guruh chatiga xabar berish
    if deal.get("group_chat_id"):
        try:
            await bot.send_message(
                deal["group_chat_id"],
                f"🎉 <b>MABLAG' SOTUVCHI KARTASIGA MUVAFFAQIYATLI O'TKAZILDI!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"<b>[ ✅ TO'LOV O'TKAZILDI ]</b>\n\n"
                f"Garant Admini sotuvchi @{esc_html(deal['seller_username'])} ning <code>{card_f}</code> ({esc_html(owner_name)}) kartasiga "
                f"<b>{amt_f} so'm</b> pulni to'liq o'tkazib berdi!\n\n"
                f"📅 <b>Sana va vaqt:</b> <code>{now_str}</code>\n"
                f"🤖 <b>Kafillik xizmati:</b> {bot_un}\n\n"
                f"🛡 Kafil botidan foydalanganingiz uchun rahmat! Savdo 100% xavfsiz va muvaffaqiyatli yakunlandi."
            )
        except Exception:
            pass

    # Sotuvchiga to'g'ridan-to'g'ri RASMIY TO'LOV CHEKI yuborish
    if seller_uid:
        try:
            receipt_msg = (
                f"🧾 <b>RASMIY TO'LOV CHEKI</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"<b>[ ✅ TO'LOV MUVAFFAQIYATLI O'TKAZILDI ]</b>\n\n"
                f"💰 <b>To'lov summasi:</b> <b>{amt_f} so'm</b>\n"
                f"💳 <b>Qabul qiluvchi karta:</b> <code>{card_f}</code>\n"
                f"👤 <b>Karta egasi:</b> <b>{esc_html(owner_name)}</b>\n"
                f"🆔 <b>Qabul qiluvchi ID:</b> <code>{seller_uid}</code>\n"
                f"📅 <b>Sana va vaqt:</b> <code>{now_str}</code>\n"
                f"🤖 <b>Xizmat ko'rsatuvchi bot:</b> {bot_un}\n"
                f"📦 <b>Bitim:</b> #{d_id} ({esc_html(deal.get('title', 'Tovar'))})\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✨ <i>Kelishilgan mablag' kartangizga muvaffaqiyatli o'tkazildi. Xizmatimizdan foydalanganingiz uchun tashakkur!</i>"
            )
            await bot.send_message(seller_uid, receipt_msg)
        except Exception as e:
            logger.warning(f"Sotuvchiga chek yuborishda xato: {e}")

    # Isbotlar kanaliga to'lov chekini avtomatik joylash
    try:
        await post_deal_receipt_to_proofs_channel(deal, now_str)
    except Exception:
        pass

    try:
        await call.message.edit_text(
            call.message.html_text + f"\n\n✅ <b>ADMIN TASDIQLADI:</b> Pul sotuvchi kartasiga o'tkazildi va rasmiy chek yuborildi!\n📅 {now_str}",
            reply_markup=None
        )
    except Exception:
        pass

@router.callback_query(StateFilter("*"), F.data == "adm_ai_chat")
async def adm_ai_chat_report(call: CallbackQuery):
    await call.answer()
    report = await analyze_deals_for_admin()
    await call.message.answer(report)

@router.callback_query(StateFilter("*"), F.data == "adm_withdrawals")
async def adm_withdrawals_cb(call: CallbackQuery):
    await call.answer()
    rows = db.q("SELECT * FROM withdrawals WHERE status='pending' ORDER BY created_at ASC LIMIT 10")
    if not rows:
        await call.message.answer("Kutilayotgan pul yechish so'rovlari yo'q.")
        return
    for w in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ To'landi deb belgilash", callback_data=f"adm_pay_w:{w['id']}")]
        ])
        await call.message.answer(
            f"💸 <b>SO'ROV #{w['id']}</b>\n"
            f"Foydalanuvchi: ID <code>{w['user_id']}</code>\n"
            f"Summa: <b>{fmt(w['amount'])} so'm</b>\n"
            f"Karta: <code>{format_card(w['card_number'])}</code> ({w['card_owner']})",
            reply_markup=kb
        )

@router.callback_query(F.data.startswith("adm_pay_w:"))
async def adm_pay_w_cb(call: CallbackQuery):
    await call.answer()
    w_id = int(call.data.split(":")[1])
    db.q("UPDATE withdrawals SET status='completed' WHERE id=?", (w_id,), commit=True)
    w = db.q("SELECT * FROM withdrawals WHERE id=?", (w_id,), one=True)
    await call.message.edit_text(f"✅ So'rov #{w_id} to'landi deb belgilandi.")
    if w:
        try:
            await bot.send_message(
                w["user_id"],
                f"🎉 <b>PULINGIZ O'TKAZIB BERILDI! (#{w_id})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Summa: <b>{fmt(w['amount'])} so'm</b>\n"
                f"Karta: <code>{format_card(w['card_number'])}</code>\n\n"
                f"Kafil xizmatidan foydalanganingiz uchun rahmat!"
            )
        except Exception:
            pass

@router.callback_query(F.data.startswith("adm_reply_ticket:"))
async def adm_reply_ticket_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    t_id = int(call.data.split(":")[1])
    await state.set_state(AdminFSM.reply_ticket_text)
    await state.update_data(reply_ticket_id=t_id)
    await call.message.answer(f"Murojaat #{t_id} uchun javob matnini kiriting:")

@router.message(AdminFSM.reply_ticket_text)
async def adm_proc_ticket_reply(msg: Message, state: FSMContext):
    data = await state.get_data()
    t_id = data["reply_ticket_id"]
    reply_text = msg.text.strip()
    await state.clear()

    ticket = db.q("SELECT * FROM ai_tickets WHERE id=?", (t_id,), one=True)
    if ticket:
        db.q("UPDATE ai_tickets SET status='answered', admin_reply=? WHERE id=?", (reply_text, t_id), commit=True)
        try:
            await bot.send_message(
                ticket["user_id"],
                f"👨‍💼 <b>ADMINISTRATOR JAVOBI:</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{reply_text}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"<i>Murojaatingiz: «{esc_html(ticket['question'])}»</i>"
            )
            await msg.answer("✅ Javob foydalanuvchiga muvaffaqiyatli yetkazildi.")
        except Exception as e:
            await msg.answer(f"Yetkazishda xatolik: {e}")

@router.callback_query(StateFilter("*"), F.data == "adm_edit_card")
async def adm_edit_card_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(AdminFSM.change_card)
    await call.message.answer("Yangi 16 xonali karta raqamini kiriting:")

@router.message(AdminFSM.change_card)
async def adm_proc_new_card(msg: Message, state: FSMContext):
    card = re.sub(r"\D", "", msg.text.strip())
    await state.update_data(new_card=card)
    await state.set_state(AdminFSM.change_owner)
    await msg.answer("Karta egasining Ism-Familiyasini kiriting:")

@router.message(AdminFSM.change_owner)
async def adm_proc_new_owner(msg: Message, state: FSMContext):
    owner = msg.text.strip().upper()
    data = await state.get_data()
    await state.clear()
    db.set_setting("card_number", data["new_card"])
    db.set_setting("card_owner", owner)
    await msg.answer(f"✅ Karta yangilandi:\n<code>{format_card(data['new_card'])}</code> ({owner})")

@router.callback_query(StateFilter("*"), F.data == "adm_edit_pct")
async def adm_edit_pct_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    comm_mode = db.get_setting("commission_mode", "tiered")
    curr_pct = db.get_setting("commission_percent", "5")
    mode_text = "📊 Pog'onali (5% / 4% / 3%)" if comm_mode == "tiered" else f"💼 Qat'iy ({curr_pct}%)"

    kb = [
        [InlineKeyboardButton(text="📊 Pog'onali rejim (5% / 4% / 3%)", callback_data="adm_comm_mode:tiered")],
        [InlineKeyboardButton(text="💼 Qat'iy foiz belgilash", callback_data="adm_comm_mode:fixed")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel_fsm")]
    ]
    await call.message.answer(
        f"💼 <b>KOMISSIYA SOZLAMALARI:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi faol rejim: <b>{mode_text}</b>\n\n"
        f"• <b>📊 Pog'onali rejim (Aqlli):</b>\n"
        f"  ├ 1-savdo: 0% (MUTLAQO BEPUL! 🎁)\n"
        f"  ├ 1 000 – 50 000 so'm: <b>5%</b>\n"
        f"  ├ 50 001 – 300 000 so'm: <b>4%</b>\n"
        f"  └ 300 000 so'mdan yuqori: <b>3%</b>\n\n"
        f"• <b>💼 Qat'iy foiz rejimi:</b>\n"
        f"  └ Barcha savdolar uchun o'zgarmas yagona foiz (masalan: 5% yoki 10%).\n\n"
        f"Qaysi rejimni faollashtirmoqchisiz?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )

@router.callback_query(StateFilter("*"), F.data.startswith("adm_comm_mode:"))
async def adm_set_comm_mode_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    mode = call.data.split(":")[1]
    if mode == "tiered":
        db.set_setting("commission_mode", "tiered")
        await call.message.edit_text(
            "✅ <b>Pog'onali aqlli komissiya tizimi faollashtirildi!</b>\n\n"
            "• 1-savdo: 0% (MUTLAQO BEPUL)\n"
            "• 50 000 so'mgacha: 5%\n"
            "• 300 000 so'mgacha: 4%\n"
            "• 300 000 so'mdan yuqori: 3%"
        )
    else:
        db.set_setting("commission_mode", "fixed")
        await state.set_state(AdminFSM.change_commission)
        await call.message.answer(
            "Yangi qat'iy komissiya foizini kiriting (masalan: <code>5</code> yoki <code>10</code>):",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
        )

@router.message(AdminFSM.change_commission)
async def adm_proc_new_pct(msg: Message, state: FSMContext):
    if any(w in (msg.text or "").lower() for w in ["bekor", "cancel"]) or (msg.text and msg.text.startswith("❌")):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return
    txt = msg.text.strip()
    if not txt.isdigit():
        await msg.answer("Faqat butun son kiriting:")
        return
    db.set_setting("commission_percent", txt)
    db.set_setting("commission_mode", "fixed")
    await state.clear()
    await msg.answer(f"✅ Qat'iy komissiya foizi {txt}% ga o'zgartirildi va faollashtirildi.", reply_markup=main_menu_keyboard(msg.from_user.id))

# ============================ 16c. EMOJILAR (IKONKALAR) BOSHQARUVI ============================
@router.callback_query(StateFilter("*"), F.data == "adm_emojis_menu")
async def adm_emojis_menu_cb(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()

    kb = []
    row = []
    for slot, title in EMOJI_SLOTS.items():
        custom_id = db.get_setting(f"custom_emoji_{slot}", "")
        status = "✨" if custom_id else "➖"
        btn_text = f"{slot} {title} {status}"
        row.append(InlineKeyboardButton(text=btn_text, callback_data=f"adm_set_emoji:{slot}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)

    kb.append([InlineKeyboardButton(text="♻️ Barchasini standart holatga qaytarish", callback_data="adm_reset_all_emojis")])
    kb.append([InlineKeyboardButton(text="🔙 Admin Panelga qaytish", callback_data="adm_back_to_panel")])

    text = (
        f"{E('👑')} <b>TELEGRAM QIMIRLAYDIGAN (CUSTOM) EMOJILAR BOSHQARUVI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Botdagi barcha asosiy bo'lim ikonkalari ro'yxati:\n"
        f"• ✨ — Qimirlaydigan (Custom) animatsiyali emoji sozlangan\n"
        f"• ➖ — Standart oddiy Telegram emoji ishlatilmoqda\n\n"
        f"<i>O'zgartirmoqchi bo'lgan ikonkaning ustiga bosing:</i>"
    )
    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@router.callback_query(StateFilter("*"), F.data == "adm_back_to_panel")
async def adm_back_to_panel_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await admin_panel_handler(call.message, state)

@router.callback_query(StateFilter("*"), F.data.startswith("adm_set_emoji:"))
async def adm_set_emoji_slot_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    slot = call.data.split(":", 1)[1]
    title = EMOJI_SLOTS.get(slot, "Ikonka")
    await state.set_state(AdminFSM.set_custom_emoji_slot)
    await state.update_data(target_emoji_slot=slot)

    current_custom = db.get_setting(f"custom_emoji_{slot}", "")
    status_str = f"Hozirgi ID: <code>{current_custom}</code>" if current_custom else "Hozirda standart"

    await call.message.answer(
        f"🎭 <b>{slot} «{title}» IKONKASINI O'ZGARTIRISH</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi ko'rinish: {E(slot)} ({status_str})\n\n"
        f"Ushbu ikonka o'rniga qo'ymoqchi bo'lgan Telegram qimirlaydigan (Premium) yoki oddiy emojini chatga yuboring:\n"
        f"<i>(Yoki emoji ID raqamini kiriting. Standartga qaytarish uchun <code>/reset</code> deb yozing)</i>\n\n"
        f"Bekor qilish uchun: ❌ Bekor qilish yoki /cancel",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
    )

@router.message(AdminFSM.set_custom_emoji_slot)
async def adm_proc_set_emoji_slot(msg: Message, state: FSMContext):
    if any(w in (msg.text or "").lower() for w in ["bekor", "cancel"]) or (msg.text and msg.text.startswith("❌")):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    data = await state.get_data()
    slot = data.get("target_emoji_slot", "")
    if not slot or slot not in EMOJI_SLOTS:
        await state.clear()
        await msg.answer("Xatolik: slot topilmadi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    if msg.text and msg.text.strip().lower() in ("/reset", "reset", "standart"):
        db.set_setting(f"custom_emoji_{slot}", "")
        clear_emoji_cache()
        await state.clear()
        await msg.answer(
            f"✅ <b>{slot} «{EMOJI_SLOTS[slot]}» ikonksi standart holatga qaytarildi!</b>",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
        return

    custom_id = None
    if msg.entities:
        for ent in msg.entities:
            if ent.type == "custom_emoji" and ent.custom_emoji_id:
                custom_id = str(ent.custom_emoji_id)
                break

    if not custom_id and msg.text:
        txt = msg.text.strip()
        if txt.isdigit():
            custom_id = txt

    if not custom_id:
        await msg.answer("⚠️ Qimirlaydigan emoji yoki to'g'ri emoji ID raqami aniqlanmadi. Iltimos, qaytadan yuboring:")
        return

    db.set_setting(f"custom_emoji_{slot}", custom_id)
    clear_emoji_cache()
    await state.clear()

    preview = f'<tg-emoji emoji-id="{custom_id}">{slot}</tg-emoji>'
    await msg.answer(
        f"✅ <b>{slot} «{EMOJI_SLOTS[slot]}» ikonksi muvaffaqiyatli yangilandi!</b>\n\n"
        f"Yangi ko'rinishi: {preview}\n"
        f"Emoji ID: <code>{custom_id}</code>\n\n"
        f"Endi botdagi barcha xabarlarda ushbu qimirlaydigan emoji ko'rsatiladi!",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

@router.callback_query(StateFilter("*"), F.data == "adm_reset_all_emojis")
async def adm_reset_all_emojis_cb(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    for slot in EMOJI_SLOTS:
        db.set_setting(f"custom_emoji_{slot}", "")
    clear_emoji_cache()
    await call.message.edit_text("✅ <b>Barcha emojilar standart holatga qaytarildi!</b>")

@router.callback_query(StateFilter("*"), F.data == "adm_edit_custom_emoji")
async def adm_edit_custom_emoji_alias(call: CallbackQuery):
    await adm_emojis_menu_cb(call)

@router.callback_query(StateFilter("*"), F.data == "adm_edit_ref_reward")
async def adm_edit_ref_reward_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminFSM.change_ref_reward)
    curr_rew = db.get_setting("referral_reward_amount", "100")
    await call.message.answer(
        f"🎁 <b>REFERAL MUKOFOTI SUMMASINI O'ZGARTIRISH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi mukofot summasi: <b>{fmt(curr_rew)} so'm</b> (har bir yangi tasdiqlangan foydalanuvchi uchun).\n\n"
        f"Yangi summani so'mda kiriting (masalan: <code>150</code> yoki <code>200</code>):",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
    )

@router.message(AdminFSM.change_ref_reward)
async def adm_proc_change_ref_reward(msg: Message, state: FSMContext):
    if any(w in (msg.text or "").lower() for w in ["bekor", "cancel"]) or (msg.text and msg.text.startswith("❌")):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    txt = (msg.text or "").strip()
    if not txt.isdigit() or int(txt) <= 0:
        await msg.answer("Iltimos, musbat butun son kiriting (masalan: 100 yoki 200):")
        return

    new_val = int(txt)
    db.set_setting("referral_reward_amount", str(new_val))
    await state.clear()
    await msg.answer(
        f"✅ <b>Referal mukofoti muvaffaqiyatli yangilandi!</b>\n\n"
        f"Endi har bir yangi referal uchun <b>{fmt(new_val)} so'm</b> mukofot beriladi.",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

@router.callback_query(StateFilter("*"), F.data == "adm_edit_admin_user")
async def adm_edit_admin_user_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminFSM.change_admin_user)
    curr = db.get_setting("admin_username", "")
    curr_id = db.get_setting("admin_id", "")
    curr_text = f"@{curr.lstrip('@')}" if curr else (f"ID: {curr_id}" if curr_id else f"ID: {ADMIN_IDS[0]}")
    await call.message.answer(
        f"👤 <b>ADMIN USERNI ALMASHTIRISH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi asosiy admin: <b>{curr_text}</b>\n\n"
        f"Yangi admin foydalanuvchisini kiriting:\n"
        f"• Telegram @username (masalan: <code>@yangi_admin</code>)\n"
        f"• Yoki Telegram ID raqami (masalan: <code>6125160021</code>)\n\n"
        f"<i>Ushbu sozlama barcha joylarda (SOS bo'limi, murojaatlar, aloqa) avtomatik o'zgaradi.</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
    )

@router.message(AdminFSM.change_admin_user)
async def adm_proc_change_admin_user(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    raw = msg.text.strip()
    clean = raw.lstrip("@").strip()

    if clean.isdigit():
        new_id = int(clean)
        custom = db.get_setting("extra_admins", "")
        admins_list = [x.strip() for x in custom.split(",") if x.strip()]
        if str(new_id) not in admins_list:
            admins_list.append(str(new_id))
            db.set_setting("extra_admins", ",".join(admins_list))
        db.set_setting("admin_id", str(new_id))
        res_text = f"Telegram ID: <code>{new_id}</code>"
    else:
        db.set_setting("admin_username", clean)
        res_text = f"@{clean}"

    await state.clear()
    await msg.answer(
        f"✅ <b>Admin user muvaffaqiyatli almashtirildi!</b>\n\n"
        f"Yangi admin: <b>{res_text}</b>\n"
        f"Endi botning barcha bo'limlarida ushbu yangi admin ko'rsatiladi.",
        reply_markup=main_menu_keyboard(msg.from_user.id)
    )

@router.callback_query(StateFilter("*"), F.data == "adm_edit_proofs_channel")
async def adm_edit_proofs_channel_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminFSM.change_proofs_channel)
    curr_link = db.get_setting("proofs_channel_link", "")
    curr_id = db.get_setting("proofs_channel_id", "")
    curr_text = curr_link or (f"ID: {curr_id}" if curr_id else "Ulanmagan")
    await call.message.answer(
        f"📢 <b>ISBOTLAR KANALINI SOZLASH:</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hozirgi kanal: <b>{curr_text}</b>\n\n"
        f"📌 <b>Qo'llanma:</b>\n"
        f"1. Yangi kanal oching (yoki mavjud kanaldan foydalaning).\n"
        f"2. Botni ushbu kanalga <b>ADMINISTRATOR</b> qilib qo'shing (xabar yozish huquqi bilan).\n"
        f"3. Kanalning <b>@username</b> manzilini (masalan: <code>@mening_isbotlarim</code>) yoki ID raqamini (masalan: <code>-1001234567890</code>) bu yerga yuboring.\n\n"
        f"<i>Bot ushbu kanalga to'lov cheklari va qora ro'yxatdagilarni avtomatik joylab boradi.</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
    )

@router.message(AdminFSM.change_proofs_channel)
async def adm_proc_change_proofs_channel(msg: Message, state: FSMContext):
    if any(w in msg.text.lower() for w in ["bekor", "cancel"]) or msg.text.startswith("❌"):
        await state.clear()
        await msg.answer("Bekor qilindi.", reply_markup=main_menu_keyboard(msg.from_user.id))
        return

    raw = msg.text.strip()
    clean_un = re.sub(r"^(https?:\/\/)?(www\.)?t\.me\/", "", raw).split('/')[0].split('?')[0].lstrip('@').strip()

    if raw.startswith("-100") or (raw.startswith("-") and raw[1:].isdigit()):
        target = int(raw)
    elif raw.isdigit():
        target = int(f"-100{raw}")
    else:
        target = f"@{clean_un}"

    try:
        chat = await bot.get_chat(target)
        bot_member = await bot.get_chat_member(chat.id, bot.id)
        if bot_member.status not in ("administrator", "creator"):
            await msg.answer(
                "❌ <b>Bot ushbu kanalda administrator emas!</b>\n\n"
                "Iltimos, avval botni kanalga admin qilib qo'shing va xabar yuborish huquqini bering, so'ngra kanal manzilini qayta yuboring."
            )
            return

        ch_id = str(chat.id)
        ch_title = chat.title or "Isbotlar kanali"
        if chat.username:
            ch_link = f"https://t.me/{chat.username}"
        else:
            try:
                invite = await bot.create_chat_invite_link(chat.id)
                ch_link = invite.invite_link
            except Exception:
                ch_link = chat.invite_link or f"https://t.me/{clean_un}"

        db.set_setting("proofs_channel_id", ch_id)
        db.set_setting("proofs_channel_link", ch_link)
        db.set_setting("proofs_channel_title", ch_title)

        await state.clear()
        await msg.answer(
            f"✅ <b>Isbotlar kanali muvaffaqiyatli ulandi!</b>\n\n"
            f"📢 <b>Kanal:</b> {esc_html(ch_title)}\n"
            f"🔗 <b>Havola:</b> {ch_link}\n"
            f"🆔 <b>Kanal ID:</b> <code>{ch_id}</code>\n\n"
            f"Endi yakunlangan savdolar to'lov cheki va firibgarlar haqidagi ogohlantirishlar avtomatik shu kanalga joylanadi.",
            reply_markup=main_menu_keyboard(msg.from_user.id)
        )
    except Exception as e:
        logger.warning(f"Isbotlar kanalini ulashda xato: {e}")
        await msg.answer(
            f"❌ <b>Kanal topilmadi yoki xatolik yuz berdi:</b>\n<i>{esc_html(str(e))}</i>\n\n"
            f"Iltimos, manzilni to'g'ri kiritganingizni va bot kanalga admin qilib qo'shilganini tekshirib qaytadan yuboring."
        )

# ============================ 16b. TO'LIQ TIZIM ZAXIRASI VA TIKLASH (ADMIN) ============================
@router.callback_query(StateFilter("*"), F.data == "adm_full_backup_dl")
async def adm_full_backup_dl_cb(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer("Zaxira nusxa tayyorlanmoqda...")
    now_dt = datetime.now(TZ)
    now_str = now_dt.strftime("%Y-%m-%d_%H-%M-%S")
    backup_bytes = db.export_full_system_backup_json()
    doc = BufferedInputFile(backup_bytes, filename=f"system_full_backup_{now_str}.json")

    total_u = db.q("SELECT COUNT(*) c FROM users", one=True)["c"]
    total_d = db.q("SELECT COUNT(*) c FROM deals", one=True)["c"]
    total_ch = db.q("SELECT COUNT(*) c FROM user_channels WHERE is_active=1", one=True)["c"]

    caption = (
        f"📥 <b>TO'LIQ TIZIM ZAXIRA NUSXASI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 <b>Sana:</b> <code>{now_dt.strftime('%d.%m.%Y %H:%M:%S')}</code>\n"
        f"👥 <b>Foydalanuvchilar:</b> {total_u} ta\n"
        f"📦 <b>Bitimlar:</b> {total_d} ta\n"
        f"📢 <b>Ulangan kanallar:</b> {total_ch} ta\n"
        f"💾 <b>Fayl hajmi:</b> {len(backup_bytes)} bayt\n\n"
        f"ℹ️ <i>Ushbu faylni saqlab qo'ying. Render deploy yoki qayta ishga tushganda ma'lumotlarni to'liq tiklash uchun foydalaniladi.</i>"
    )
    await call.message.answer_document(document=doc, caption=caption)

@router.callback_query(StateFilter("*"), F.data == "adm_full_backup_ul")
async def adm_full_backup_ul_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat berilmagan!", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminFSM.upload_full_backup)
    await call.message.answer(
        "📤 <b>TO'LIQ TIZIM ZAXIRASINI TIKLASH</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Barcha 11 ta jadvalni (barcha foydalanuvchilar, telefon raqamlari, hisoblar, bitimlar, kartalar, sozlamalar va kanallar) tiklash uchun "
        "avval yuklab olingan <b>.json</b> zaxira faylini shu yerga hujjat (file) sifatida yuboring:\n\n"
        "<i>Bekor qilish uchun ❌ Bekor qilish tugmasini bosing yoki /cancel yozing.</i>",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Bekor qilish")]], resize_keyboard=True)
    )

@router.message(AdminFSM.upload_full_backup, F.document)
async def process_full_backup_doc(msg: Message, state: FSMContext):
    if not is_admin(msg.from_user.id):
        return
    doc = msg.document
    if not doc.file_name.endswith(".json"):
        await msg.answer("⚠️ Iltimos, faqat <b>.json</b> kengaytmali to'liq zaxira faylini yuboring:")
        return

    wait_msg = await msg.answer("⏳ <i>Zaxira fayli qabul qilindi, barcha 11 ta jadval bazaga tiklanmoqda...</i>")
    try:
        file_obj = await bot.get_file(doc.file_id)
        file_bytes = await bot.download_file(file_obj.file_path)
        raw_data = file_bytes.read()
        ok, stats = db.import_full_system_backup_json(raw_data)
        clear_emoji_cache()
        await state.clear()
        if ok:
            stats_text = (
                f"✅ <b>TO'LIQ TIZIM MUVAFFAQIYATLI TIKLANDI!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👥 Foydalanuvchilar: <b>{stats.get('users', 0)} ta</b>\n"
                f"📦 Bitimlar: <b>{stats.get('deals', 0)} ta</b>\n"
                f"📢 Ulangan kanallar: <b>{stats.get('user_channels', 0)} ta</b>\n"
                f"📢 Majburiy kanallar: <b>{stats.get('mandatory_channels', 0)} ta</b>\n"
                f"⚙️ Tizim sozlamalari: <b>{stats.get('settings', 0)} ta</b>\n"
                f"🚫 Qora ro'yxat: <b>{stats.get('blacklist', 0)} ta</b>\n"
                f"⚖️ Shikoyatlar: <b>{stats.get('complaints', 0)} ta</b>\n"
                f"👥 Referallar: <b>{stats.get('referrals', 0)} ta</b>\n"
                f"💸 Pul yechishlar: <b>{stats.get('withdrawals', 0)} ta</b>\n"
                f"💬 Chat xabarlari: <b>{stats.get('deal_messages', 0)} ta</b>\n"
                f"🎫 Yordam chiptalari: <b>{stats.get('ai_tickets', 0)} ta</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎉 Barcha ma'lumotlar to'liq o'z joyiga qaytarildi!"
            )
            await wait_msg.edit_text(stats_text)
            await msg.answer("Asosiy menyu:", reply_markup=main_menu_keyboard(msg.from_user.id))
        else:
            await wait_msg.edit_text("❌ Zaxira faylini o'qishda yoki tiklashda xatolik yuz berdi. Fayl butunligini tekshiring.")
            await msg.answer("Asosiy menyu:", reply_markup=main_menu_keyboard(msg.from_user.id))
    except Exception as e:
        logger.error(f"Admin full backup import xatosi: {e}")
        await state.clear()
        await wait_msg.edit_text(f"❌ Xatolik yuz berdi: {e}")

# ============================ 17. BEKOR QILISH CALLBACK ============================
@router.callback_query(F.data.startswith("cancel_deal:"))
async def cancel_deal_cb(call: CallbackQuery):
    await call.answer("Bitim bekor qilinmoqda...")
    d_id = call.data.split(":")[1]
    deal = db.get_deal(d_id)
    if not deal:
        await call.message.answer("Bitim topilmadi.")
        return
    if deal["status"] not in ("created", "waiting_payment"):
        await call.message.answer("Muzlatilgan savdoni bekor qilib bo'lmaydi.")
        return
    now_s = datetime.now(TZ).isoformat()
    db.q("UPDATE deals SET status='cancelled', updated_at=? WHERE deal_id=?", (now_s, d_id), commit=True)
    if deal.get("payment_id"):
        await cancel_payment_async(deal["payment_id"])
    await call.message.edit_text(f"❌ <b>#{d_id}</b> raqamli bitim bekor qilindi.")

# ============================ 18. BOT ICHIDAGI SHIFRLANGAN CHAT ============================
@router.message(F.chat.type == "private", F.text)
async def private_trade_chat_router(msg: Message, state: FSMContext):
    cur_st = await state.get_state()
    if cur_st is not None or msg.text.startswith("/"):
        return

    # Asosiy menyu tugmalari bo'lsa o'tkazib yuborish
    if any(k in msg.text for k in ["Tarix", "SOS", "Yordam", "Referal", "Savdo", "Firibgar", "Backup", "Zaxira", "Ariza", "Admin", "Bekor", "Isbot", "𝗜𝘀𝗯𝗼𝘁"]):
        return

    uid = msg.from_user.id
    deal = db.q("SELECT * FROM deals WHERE (buyer_id=? OR seller_id=?) AND mode='bot' AND status IN ('in_trade', 'goods_delivered', 'buyer_statement', 'seller_statement', 'waiting_seller_card', 'completed') AND (admin_payout_status IS NULL OR admin_payout_status != 'paid') ORDER BY updated_at DESC LIMIT 1", (uid, uid), one=True)
    if not deal:
        await msg.answer(
            "Assalomu alaykum! Kerakli bo'limni tanlash uchun pastdagi menyudan foydalaning:",
            reply_markup=main_menu_keyboard(uid)
        )
        return

    is_buyer = (uid == deal["buyer_id"])
    target_id = deal["seller_id"] if is_buyer else deal["buyer_id"]
    role = "Xaridor" if is_buyer else "Sotuvchi"
    sender_tag = f"@{msg.from_user.username}" if msg.from_user.username else f"{role} ({uid})"
    text_content = msg.text.strip()
    now_s = datetime.now(TZ).isoformat()

    db.log_deal_message(deal["deal_id"], uid, sender_tag, role, text_content)

    # Real-vaqtda AI chat qorovuli (Xavfsizlik va odob nazorati)
    is_alert, alert_type, alert_msg = await ai_chat_guardian(text_content, {"deal_status": deal["status"], "sender_tag": sender_tag})
    if is_alert:
        await msg.reply(alert_msg)
        if alert_type == "profanity":
            profane_str = deal.get("profane_users") or ""
            profane_list = [x for x in profane_str.split(",") if x]
            if str(uid) not in profane_list:
                profane_list.append(str(uid))
                db.q("UPDATE deals SET profane_users=? WHERE deal_id=?", (",".join(profane_list), deal["deal_id"]), commit=True)
        if target_id:
            try:
                await bot.send_message(target_id, alert_msg)
            except Exception:
                pass

    if target_id:
        try:
            await bot.send_message(
                target_id,
                f"💬 <b>{role} ({esc_html(sender_tag)}):</b>\n{esc_html(text_content)}"
            )
        except Exception:
            pass

    # 1. Mahsulot topshirilgach xaridor tasdig'i ("oldim")
    if is_buyer and deal["status"] in ("in_trade", "goods_delivered") and any(w in text_content.lower() for w in [
        "men oldim", "oldim", "tekshirdim", "qabul qildim", "parol to'g'ri", "ishladi",
        "akini oldim", "akkni oldim", "akkauntni oldim", "tovarni oldim", "savdo yakunlandi"
    ]):
        db.q("UPDATE deals SET status='buyer_statement', updated_at=? WHERE deal_id=?", (now_s, deal["deal_id"]), commit=True)
        sample_buyer_stmt = f"Men {deal['title']}ni to'liq qabul qilib oldim, hech qanday da'voyim yo'q, agar keyinchalik muammo bo'lsa yoki sotuvchi qaytarib olsa, bot javob bermaydi"
        await msg.answer(
            f"✅ <b>Xaridor mahsulot olinganini tasdiqladi!</b>\n\n"
            f"1️⃣ <b>OLUVCHIDAN RASMIY TILXAT-ARIZA:</b>\n"
            f"Xaridor @{esc_html(deal['buyer_username'])}, quyidagi tayyor matn ustiga bosing (nusxalanadi) va yuboring:\n\n"
            f"✍️ <code>{esc_html(sample_buyer_stmt)}</code>"
        )
        return

    # 2. Oluvchi arizasini tekshirish
    if deal["status"] == "buyer_statement" and is_buyer:
        sample_buyer_stmt = f"Men {deal['title']}ni to'liq qabul qilib oldim, hech qanday da'voyim yo'q, agar keyinchalik muammo bo'lsa yoki sotuvchi qaytarib olsa, bot javob bermaydi"
        sample_seller_stmt = "Men agar sotilgan narsani qaytarib olsam yoki aldov qilsam, qora ro'yxatga solishingizga roziman va to'liq javobgarlikni bo'ynimga olaman"

        is_valid_stmt, stmt_summary = await verify_statement_with_ai_async(text_content, "buyer", deal)

        if is_valid_stmt:
            db.q("UPDATE deals SET buyer_statement=?, status='seller_statement', updated_at=? WHERE deal_id=?", (text_content, now_s, deal["deal_id"]), commit=True)
            await msg.answer(
                f"✅ <b>Arizangiz qabul qilindi!</b>\n\nEndi sotuvchidan kafolat arizasi kutilmoqda."
            )
            if deal["seller_id"]:
                try:
                    await bot.send_message(
                        deal["seller_id"],
                        f"✅ <b>Oluvchi arizasi qabul qilindi!</b>\n\n"
                        f"2️⃣ <b>SOTUVCHIDAN RASMIY KAFOLAT-TILXAT:</b>\n"
                        f"Sotuvchi @{esc_html(deal['seller_username'])}, mahsulot bo'yicha kafolat arizangizni nusxalab yuboring (ustiga bosing):\n\n"
                        f"✍️ <code>{esc_html(sample_seller_stmt)}</code>"
                    )
                except Exception:
                    pass
            return
        else:
            await msg.reply(
                f"❌ <b>Arizangiz qabul qilinmadi (Xatolik yoki rad etish aniqlandi)!</b>\n\n"
                f"{stmt_summary}\n\n"
                f"Iltimos, arizani namunadagidek to'g'ri va to'liq qilib qaytadan yozing (ustiga bossangiz nusxalanadi):\n\n"
                f"✍️ <code>{esc_html(sample_buyer_stmt)}</code>"
            )
            return

    # 3. Sotuvchi kafolat arizasini tekshirish
    if deal["status"] == "seller_statement" and not is_buyer:
        sample_seller_stmt = "Men agar sotilgan narsani qaytarib olsam yoki aldov qilsam, qora ro'yxatga solishingizga roziman va to'liq javobgarlikni bo'ynimga olaman"

        is_valid_stmt, stmt_summary = await verify_statement_with_ai_async(text_content, "seller", deal)

        if is_valid_stmt:
            db.q("UPDATE deals SET seller_statement=?, status='waiting_seller_card', updated_at=? WHERE deal_id=?", (text_content, now_s, deal["deal_id"]), commit=True)
            db.q("UPDATE users SET completed_deals=completed_deals+1 WHERE user_id=?", (deal["buyer_id"],), commit=True)
            if deal["seller_id"]:
                db.q("UPDATE users SET completed_deals=completed_deals+1 WHERE user_id=?", (deal["seller_id"],), commit=True)

            bot_info = await bot.get_me()
            bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

            card_template = (
                "1. Karta raqam: \n"
                "2. Karta raqam egasi: \n"
                f"3. ID raqamingiz: {msg.from_user.id}"
            )

            await msg.answer(
                f"🎉 <b>HAR IKKALA TOMON ARIZALARI QABUL QILINDI!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Sotuvchi @{esc_html(deal['seller_username'])}, kelishilgan <b>{fmt(deal['amount'])} so'm</b> mablag'ni kartangizga qabul qilib olish uchun quyidagi tayyor shablonni to'ldirib yuboring:\n\n"
                f"👇 <b>Ustiga bosing (nusxalanadi), to'ldiring va shu yerga yuboring:</b>\n"
                f"<code>{card_template}</code>\n\n"
                f"📌 <b>Shablonni to'ldirish tartibi:</b>\n"
                f"1. <b>Karta raqam:</b> 16 xonali plastik kartangiz (Uzcard / Humo)\n"
                f"2. <b>Karta raqam egasi:</b> Karta egasining Ism va Familiyasi\n"
                f"3. <b>ID raqamingiz:</b> O'zingizning shaxsiy Telegram ID raqamingiz\n\n"
                f"💡 <i>Telegram ID raqamingizni bilish uchun {bot_un} da /id bosing yoki @userinfobot orqali oling.</i>"
            )
            return
        else:
            await msg.reply(
                f"❌ <b>Kafolat arizangiz qabul qilinmadi (Noto'g'ri yozildi)!</b>\n\n"
                f"{stmt_summary}\n\n"
                f"Iltimos, namunadagidek to'g'ri va to'liq qilib qaytadan yozing (ustiga bossangiz nusxalanadi):\n\n"
                f"✍️ <code>{esc_html(sample_seller_stmt)}</code>"
            )
            return

    # 4. Sotuvchi shablonni to'ldirib yuborganda
    if deal["status"] in ("waiting_seller_card", "completed") and not is_buyer:
        # Karta allaqachon yuborilgan bo'lsa - faqat bir marta yuboriladi
        if deal.get("seller_card"):
            await msg.reply(
                "ℹ️ <b>Sizning to'lov rekvizitlaringiz allaqachon qabul qilingan va adminga yuborilgan!</b>\n"
                "Admin to'lovni o'tkazishi bilan sizga rasmiy to'lov cheki yuboriladi. "
                "Iltimos, qayta yubormang va to'lovni kuting."
            )
            return

        card_num, owner_name, id_val, err = parse_seller_card_submission(text_content, msg.from_user.id)
        bot_info = await bot.get_me()
        bot_un = f"@{bot_info.username}" if bot_info and bot_info.username else "@Xavsizsavdobot"

        if err:
            card_template = (
                "1. Karta raqam: \n"
                "2. Karta raqam egasi: \n"
                f"3. ID raqamingiz: {msg.from_user.id}"
            )
            await msg.reply(
                f"{err}\n\n"
                f"👇 <b>Tayyor shablondan foydalaning (ustiga bosib nusxalang):</b>\n"
                f"<code>{card_template}</code>\n\n"
                f"💡 <i>O'z Telegram ID raqamingizni {bot_un} botiga kirib /start yoki /id bosib bilib olishingiz mumkin.</i>"
            )
            return

        db.q(
            "UPDATE deals SET seller_card=?, seller_card_owner=?, seller_id=?, status='completed', updated_at=? WHERE deal_id=?",
            (card_num, owner_name, msg.from_user.id, now_s, deal["deal_id"]),
            commit=True
        )

        buyer = db.get_user(deal["buyer_id"])
        buyer_deals = buyer["completed_deals"] if buyer else 1
        payout = calculate_payout_details(deal, buyer_deals - 1)

        await msg.answer(
            f"✅ <b>Sizning so'rovingiz adminga yuborildi!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💳 <b>Karta raqam:</b> <code>{format_card(card_num)}</code>\n"
            f"👤 <b>Karta egasi:</b> <b>{esc_html(owner_name)}</b>\n"
            f"🆔 <b>Tasdiqlangan Telegram ID:</b> <code>{msg.from_user.id}</code>\n"
            f"💵 <b>O'tkaziladigan sof summa:</b> <b>{fmt(payout['net_to_seller'])} so'm</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⏳ <b>Tez orada pulingiz kartangizga tushadi!</b>\n\n"
            f"Admin pulni kartangizga o'tkazishi bilan ushbu bot orqali rasmiy to'lov cheki olasiz!"
        )

        admin_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Sotuvchiga pul tashlandi", callback_data=f"adm_paid_seller:{deal['deal_id']}")]
        ])

        for a_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    a_id,
                    f"💰 <b>SAVDO YAKUNLANDI! SOTUVCHIGA PUL O'TKAZING:</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Bitim: <b>#{deal['deal_id']}</b>\n"
                    f"Tovar: <b>{esc_html(deal['title'])}</b>\n"
                    f"Xaridor: @{esc_html(deal['buyer_username'])} (ID: <code>{deal['buyer_id']}</code>)\n"
                    f"Sotuvchi: @{esc_html(deal['seller_username'])} (ID: <code>{msg.from_user.id}</code>)\n\n"
                    f"💳 <b>Sotuvchi kartasi:</b> <code>{format_card(card_num)}</code>\n"
                    f"👤 <b>Karta egasi:</b> <b>{esc_html(owner_name)}</b>\n"
                    f"🆔 <b>Telegram ID:</b> <code>{msg.from_user.id}</code>\n\n"
                    f"📊 <b>AI MOLIYAVIY HISOB-KITOBI:</b>\n"
                    f"• Savdo summasi: <b>{fmt(deal['amount'])} so'm</b>\n"
                    f"• Kafil komissiyasi ({payout['fee_pct']}%): <b>{fmt(payout['fee'])} so'm</b>\n"
                    f"• Jami to'langan depozit: <b>{fmt(payout['total_paid'])} so'm</b>\n"
                    f"• 💵 <b>SOTUVCHIGA O'TKAZILADIGAN SUMMA:</b> <code>{fmt(payout['net_to_seller'])} so'm</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Sotuvchi kartasiga pulni tashlab, quyidagi tugmani bosing:",
                    reply_markup=admin_kb
                )
            except Exception:
                pass
        return

# ============================ 19. RENDER DUMMY WEB SERVER ============================
async def run_render_web_server():
    try:
        async def handle_ping(request):
            return web.Response(text="OK: Kafil Escrow Bot with Gemini AI is running smoothly on Render!\n")

        app = web.Application()
        app.router.add_get("/", handle_ping)
        app.router.add_get("/health", handle_ping)
        app.router.add_get("/ping", handle_ping)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", PORT)
        await site.start()
        logger.info(f"Render HTTP server '0.0.0.0':{PORT} da muvaffaqiyatli ishga tushdi.")
    except Exception as e:
        logger.warning(f"Render HTTP server ishga tushirishda xato: {e}")

# ============================ 20. ASOSIY ISHGA TUSHIRISH (MAIN) ============================
async def main():
    await run_render_web_server()
    asyncio.create_task(global_payment_watcher_loop())
    asyncio.create_task(complaints_auto_expire_loop())
    asyncio.create_task(referral_leave_checker_loop())
    asyncio.create_task(channel_autopost_loop())
    asyncio.create_task(daily_admin_backup_loop())
    logger.info(f"Kafil / Garant Boti to'liq ishga tushdi! Adminlar: {ADMIN_IDS}")
    while True:
        try:
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
            break
        except Exception as e:
            if "Unauthorized" in str(e):
                logger.critical("Bot tokeni yaroqsiz! Telegram @BotFather orqali tekshiring.")
                break
            logger.error(f"Telegram polling uzilishi: {e}. 5 soniyadan so'ng qayta ulanadi...")
            await asyncio.sleep(5)

if __name__ == "__main__":
    asyncio.run(main())
