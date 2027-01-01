import asyncio
import io
import logging
import random
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from telegram import (
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
)
from telegram.error import TelegramError

from config import LIFETIME_DAYS
from database import (
    create_payment,
    current_admin_ids,
    esc,
    fetch_demos_for_plan,
    fetch_plan,
    fetch_plan_materials,
    fetch_user_approved_plans,
    get_setting,
    has_approved_payment,
    has_pending_payment,
    is_user_blocked,
    register_user,
    safe_name,
)
from ui_helpers import (
    _extract_msg_id,
    answer,
    btn,
    calculate_discounted_price,
    check_fsub_membership,
    edit_msg,
    enforce_strict_fsub,
    format_inr,
    get_fsub_config,
    replace_vars,
    reply_msg,
    reply_q,
    schedule_auto_delete,
    send_msg,
    send_msg_autodel,
    send_photo_msg,
    send_plan_materials,
    send_start_screen,
)

logger = logging.getLogger(__name__)


def generate_upi_qr_bytes(upi_id, amount_val, merchant_name="StudyStore"):
    upi_clean = (upi_id or "").strip()
    amt = f"{float(amount_val):.2f}".rstrip("0").rstrip(".")
    encoded_name = urllib.parse.quote(merchant_name)
    upi_url = f"upi://pay?pa={upi_clean}&pn={encoded_name}&am={amt}&cu=INR"

    try:
        import qrcode

        qr_obj = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=3,
        )
        qr_obj.add_data(upi_url)
        qr_obj.make(fit=True)
        img = qr_obj.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf, upi_url
    except Exception as e:
        logger.warning(f"Local QR generation failed, using API fallback: {e}")

    qr_code_api = (
        "https://api.qrserver.com/v1/create-qr-code/"
        "?size=400x400&data=" + urllib.parse.quote(upi_url)
    )
    buf = io.BytesIO()
    req = urllib.request.Request(
        qr_code_api,
        headers={"User-Agent": "Mozilla/5.0 StudyBot/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    if not data or len(data) < 100:
        raise RuntimeError("Empty QR response from API")
    buf.write(data)
    buf.seek(0)
    return buf, upi_url


async def notify_admin_new_user(bot, user):
    txt = (
        "🆕 NEW USER STARTED BOT\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Name: {esc(user.first_name or '')} {esc(user.last_name or '')}\n"
        f"🔗 Username: @{esc(user.username or 'none')}\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )
    for admin_id in current_admin_ids():
        try:
            await send_msg(bot, admin_id, txt)
        except TelegramError as e:
            logger.warning(f"new user notify {admin_id} failed: {e}")


async def delete_plan_demo_msgs(bot, chat_id, context):
    ids = context.user_data.pop("plan_demo_msgs", None) or []
    if not ids:
        return
    tasks = []
    for mid in ids:
        try:
            tasks.append(bot.delete_message(chat_id, int(mid)))
        except (ValueError, TypeError):
            continue
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def send_plan_demo_batch(bot, chat_id, user_id, pid, context, send_demos=True):
    plan = fetch_plan(pid)
    if plan is None:
        return

    protect = (get_setting("protect_content", "0") == "1") and (
        user_id not in current_admin_ids()
    )
    sent_msgs = []

    if send_demos:
        rows = fetch_demos_for_plan(pid)
        photos, videos, docs, anims = [], [], [], []
        for r in rows:
            mt, fid = r.get("media_type"), r.get("file_id")
            if not fid:
                continue
            if mt == "video":
                videos.append(fid)
            elif mt == "photo":
                photos.append(fid)
            elif mt == "animation":
                anims.append(fid)
            else:
                docs.append(fid)

        if photos:
            try:
                media = [InputMediaPhoto(fid) for fid in photos[:10]]
                msgs = await bot.send_media_group(
                    chat_id, media=media, protect_content=protect
                )
                sent_msgs.extend(msgs)
            except Exception as e:
                logger.warning(f"photo demo batch failed: {e}")

        if videos:
            try:
                media = [InputMediaVideo(fid) for fid in videos[:10]]
                msgs = await bot.send_media_group(
                    chat_id, media=media, protect_content=protect
                )
                sent_msgs.extend(msgs)
            except Exception as e:
                logger.warning(f"video demo batch failed: {e}")

        if docs:
            try:
                if len(docs) > 1:
                    media = [InputMediaDocument(fid) for fid in docs[:10]]
                    msgs = await bot.send_media_group(
                        chat_id, media=media, protect_content=protect
                    )
                    sent_msgs.extend(msgs)
                else:
                    msg = await bot.send_document(
                        chat_id, docs[0], protect_content=protect
                    )
                    sent_msgs.append(msg)
            except Exception as e:
                logger.warning(f"doc demo batch failed: {e}")

        for fid in anims[:5]:
            try:
                msg = await bot.send_animation(
                    chat_id, fid, protect_content=protect
                )
                sent_msgs.append(msg)
            except Exception as e:
                logger.warning(f"animation demo failed: {e}")

    base_price = float(plan["price"])
    name = plan["name"]
    mats = fetch_plan_materials(pid)

    cfg = get_fsub_config()
    discount_active = (
        cfg["mode"] == "optional"
        and bool(cfg["url"])
        and cfg["discount_pct"] > 0
    )
    joined = False
    if discount_active:
        joined = await check_fsub_membership(bot, user_id, strict=False)

    final_price, pct = calculate_discounted_price(base_price, joined)
    disc_price, _ = calculate_discounted_price(base_price, True)

    if plan.get("plan_message") and plan["plan_message"].strip():
        msg = replace_vars(plan["plan_message"], plan=plan, user=None)
        if discount_active and not joined:
            msg += (
                f"\n\n🏆 Join Channel for {pct:g}% OFF: "
                f"Pay {format_inr(disc_price)} instead of "
                f"<s>{format_inr(base_price)}</s> — tap Verify Joined after joining!"
            )
        elif discount_active and joined:
            msg += (
                f"\n\n✅ Channel Discount Applied ({pct:g}% OFF): "
                f"Pay {format_inr(final_price)} instead of "
                f"<s>{format_inr(base_price)}</s>"
            )
    else:
        lines = [
            f"🔹 {name}",
            "▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰▰",
            f"❇️ Price: {format_inr(base_price)}",
            "🚀 Instant Auto-Delivery",
        ]
        if mats:
            lines.append(f"📚 Includes: {len(mats)} Videos & PDFs")
        if discount_active and not joined:
            lines.append(
                f"🏆 Join Channel for {pct:g}% OFF: Pay {format_inr(disc_price)} "
                f"instead of <s>{format_inr(base_price)}</s> — tap Verify Joined after joining!"
            )
        elif discount_active and joined:
            lines.append(
                f"✅ Channel Discount Applied ({pct:g}% OFF): Pay {format_inr(final_price)} "
                f"instead of <s>{format_inr(base_price)}</s>"
            )
        msg = "\n".join(lines)

    kb_rows = []
    if discount_active and not joined:
        kb_rows.append([
            btn(f"🔔 Join Channel (-{pct:g}%)", url=cfg["url"], style="primary"),
            btn(f"✅ Verify Joined (-{pct:g}%)", f"plan:fsub_verify:{pid}", style="primary"),
        ])
        kb_rows.append([btn("💳 Pay Now", f"plan:pay:{pid}", style="success")])
    else:
        kb_rows.append([
            btn(f"💳 Pay Now ({format_inr(final_price)})", f"plan:pay:{pid}", style="success")
        ])
    kb_rows.append([btn("👑 BACK TO HOME", "menu:home", style=None)])
    kb = InlineKeyboardMarkup(kb_rows)

    try:
        main = await send_msg(bot, chat_id, msg, reply_markup=kb)
        if main:
            sent_msgs.append(main)
    except Exception as e:
        logger.warning(f"plan detail send failed: {e}")

    try:
        for m in sent_msgs:
            schedule_auto_delete(context, chat_id, m)
    except Exception as e:
        logger.warning(f"plan demo autodel failed: {e}")

    context.user_data["plan_demo_msgs"] = [
        str(m.message_id) for m in sent_msgs if m
    ]


# ==================== COMMANDS ====================

async def start(update, context):
    if not update.message:
        return
    user = update.effective_user
    if user is None:
        return
    is_new = register_user(user)
    if is_new:
        asyncio.create_task(notify_admin_new_user(context.bot, user))
    if is_user_blocked(user.id):
        await reply_msg(update, "⛔ You are blocked.")
        return
    await send_start_screen(context.bot, update.effective_chat.id, context=context)


async def mycourses_cmd(update, context):
    if not update.message:
        return
    user = update.effective_user
    if user is None:
        return
    if is_user_blocked(user.id):
        await reply_msg(update, "⛔ You are blocked.")
        return
    if await enforce_strict_fsub(context.bot, update.effective_chat.id, user.id):
        return
    await _send_my_courses(context.bot, update.effective_chat.id, user.id)


async def _send_my_courses(bot, chat_id, user_id):
    rows = fetch_user_approved_plans(user_id)
    if not rows:
        await send_msg(
            bot,
            chat_id,
            "📚 You have no active courses/plans yet.\nUse /start to browse plans!",
            reply_markup=InlineKeyboardMarkup([[btn("👑 BACK TO HOME", "menu:home")]]),
        )
        return

    kb_rows = []
    for r in rows:
        pid = r["plan_id"]
        pname = r.get("plan_name") or f"Plan #{pid}"
        mats = fetch_plan_materials(pid)
        plan = fetch_plan(pid)
        if mats:
            kb_rows.append([
                btn(
                    f"📚 {pname} ({len(mats)} Videos/PDFs)",
                    f"user:materials:{pid}",
                    style="success",
                )
            ])
        if plan and plan.get("premium_link"):
            link = plan["premium_link"]
            if link.startswith("@"):
                link = f"https://t.me/{link.lstrip('@')}"
            kb_rows.append([btn(f"🔓 Open {pname} Link", url=link, style="primary")])

    if not kb_rows:
        kb_rows.append([btn("👑 BACK TO HOME", "menu:home")])
        await send_msg(
            bot,
            chat_id,
            "📚 Your purchased plans have no downloadable files yet.",
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )
        return

    kb_rows.append([btn("👑 BACK TO HOME", "menu:home")])
    await send_msg(
        bot,
        chat_id,
        "📚 My Courses & Study Materials\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Tap below to access your videos & PDFs:",
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )


# ==================== MENU & PLAN CALLBACKS ====================

async def menu_home(q, context):
    await answer(q)
    try:
        await q.message.delete()
    except TelegramError:
        pass
    await send_start_screen(context.bot, q.message.chat_id, context=context)


async def menu_howtobuy(q, context):
    await answer(q)
    try:
        await q.message.delete()
    except TelegramError:
        pass
    msg = get_setting("howtobuy_msg", "") or "📖 How to Buy"
    kb = InlineKeyboardMarkup([[btn("🔙 Back", "menu:home", style="primary")]])
    await send_msg_autodel(
        context.bot, q.message.chat_id, msg, reply_markup=kb, context=context
    )


async def menu_support(q, context):
    await answer(q)
    try:
        await q.message.delete()
    except TelegramError:
        pass
    msg = (
        "🆘 Need Help?\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Our support team is ready to assist you.\n"
        "Tap below to reach out."
    )
    kb = InlineKeyboardMarkup([
        [btn("💬 Contact Support", "menu:support:contact", style="success")],
        [btn("🔙 Back", "menu:home", style="danger")],
    ])
    await send_msg_autodel(
        context.bot, q.message.chat_id, msg, reply_markup=kb, context=context
    )


async def menu_support_contact(q, context):
    support = (get_setting("support_id", "") or "").strip()
    if not support:
        await answer(q, "⚠️ Support contact not configured by admin yet.", True)
        return
    await answer(q)
    if support.startswith(("http://", "https://", "tg://")):
        url = support
    else:
        url = f"https://t.me/{support.lstrip('@')}"
    msg = (
        "💬 Contact Support\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Support: {support}\n"
        "Tap below to open chat."
    )
    kb = InlineKeyboardMarkup([
        [btn("💬 Open Support", url=url, style="success")],
        [btn("🔙 Back", "menu:support", style="primary")],
    ])
    await edit_msg(q, msg, reply_markup=kb)


async def menu_proof(q, context):
    await answer(q)
    try:
        await q.message.delete()
    except TelegramError:
        pass
    proof = (get_setting("proof_channel", "") or "").strip()
    rows = []
    if proof:
        if proof.startswith(("http://", "https://", "tg://")):
            url = proof
        else:
            url = f"https://t.me/{proof.lstrip('@')}"
        rows.append([btn("🏪 Join Proof Channel", url=url, style="success")])
        msg = (
            "🎯 Proof of Our Delivery\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✅ All deliveries are verified & instant.\n"
            "Join our proof channel for live updates & reviews."
        )
    else:
        msg = (
            "🎯 Proof of Our Delivery\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✅ All course deliveries are verified & automated.\n"
            "ℹ️ Public proof channel link abhi admin dwara set nahi kiya gaya hai."
        )
    rows.append([btn("🔙 Back", "menu:home", style="primary")])
    await send_msg_autodel(
        context.bot,
        q.message.chat_id,
        msg,
        reply_markup=InlineKeyboardMarkup(rows),
        context=context,
    )


async def plan_view(q, context, pid):
    await answer(q)
    plan = fetch_plan(pid)
    if plan is None or not plan.get("enabled", 1):
        await reply_q(q, "❌ Plan not available")
        return
    await delete_plan_demo_msgs(context.bot, q.message.chat_id, context)
    try:
        await q.message.delete()
    except TelegramError:
        pass
    await send_plan_demo_batch(
        context.bot, q.message.chat_id, q.from_user.id, pid, context, send_demos=True
    )


async def plan_fsub_verify(q, context, pid):
    joined = await check_fsub_membership(context.bot, q.from_user.id, strict=True)
    if not joined:
        await answer(q, "❌ Please join the channel first to unlock the discount!", True)
        return
    await answer(q, "✅ Discount unlocked!")
    try:
        await q.message.delete()
    except TelegramError:
        pass
    await send_plan_demo_batch(
        context.bot, q.message.chat_id, q.from_user.id, pid, context, send_demos=False
    )


async def plan_pay(q, context, pid):
    await answer(q)
    plan = fetch_plan(pid)
    if plan is None or not plan.get("enabled", 1):
        await reply_q(q, "❌ Plan not available")
        return

    upi = (get_setting("upi_id", "") or "").strip()
    if not upi or "@" not in upi:
        try:
            await edit_msg(
                q,
                "⚠️ UPI ID not configured yet.\nAdmin: /admin → ⚙️ Bot Settings → 🏦 UPI ID set karein.",
                reply_markup=InlineKeyboardMarkup([[btn("👑 BACK TO HOME", "menu:home")]]),
            )
        except TelegramError:
            await reply_q(q, "⚠️ UPI ID not configured yet.")
        return

    try:
        await q.message.delete()
    except TelegramError:
        pass

    base_price = float(plan["price"])
    cfg = get_fsub_config()
    joined = False
    if cfg["mode"] == "optional" and cfg["url"] and cfg["discount_pct"] > 0:
        joined = await check_fsub_membership(context.bot, q.from_user.id, strict=False)
    payable_price, pct = calculate_discounted_price(base_price, joined)

    context.user_data["pay_plan_id"] = pid
    context.user_data["pay_amount"] = payable_price

    try:
        qr, _ = generate_upi_qr_bytes(upi, payable_price, merchant_name="StudyStore")
    except Exception as e:
        logger.exception(f"QR generation failed: {e}")
        await send_msg(
            context.bot,
            q.message.chat_id,
            "⚠️ Could not generate QR code. Please contact support.",
            reply_markup=InlineKeyboardMarkup([[btn("👑 BACK TO HOME", "menu:home")]]),
        )
        return

    name = plan["name"]
    validity_days = int(plan["validity_days"])
    validity_txt = "LIFETIME" if validity_days >= LIFETIME_DAYS else f"{validity_days} DAYS"

    txn_id = f"TXN-{datetime.now().strftime('%y%m%d')}-{random.randint(1000, 9999)}"
    disc_line = ""
    if joined and payable_price < base_price:
        disc_line = f" (🏷 {pct:g}% OFF from <s>{format_inr(base_price)}</s>)"

    default_msg = (
        "💳 <b>Scan & Pay To Get Access</b>\n\n"
        f"🆔 TXN: <code>{txn_id}</code>\n"
        f"🏦 UPI: <code>{upi}</code> ✅ (tap to copy)\n\n"
        f"🔹 Plan: {name} | {validity_txt}\n"
        f"💰 Payable Amount: {format_inr(payable_price)}{disc_line}\n\n"
        "Scan the QR code or copy the UPI ID above and pay the exact amount."
    )

    if plan.get("pay_message") and plan["pay_message"].strip():
        try:
            msg = replace_vars(plan["pay_message"], plan=plan, user=q.from_user)
            if joined and payable_price < base_price:
                msg += (
                    f"\n\n✅ Channel Discount ({pct:g}% OFF): "
                    f"Pay {format_inr(payable_price)} instead of <s>{format_inr(base_price)}</s>"
                )
        except Exception as e:
            logger.warning(f"replace_vars error: {e}")
            msg = default_msg
    else:
        msg = default_msg

    kb = InlineKeyboardMarkup([
        [btn("✅ Verify Payment", f"plan:verify:{pid}", style="success")],
        [btn("👑 BACK TO HOME", "menu:home", style=None)],
    ])

    try:
        qr_sent = await send_photo_msg(
            context.bot,
            q.message.chat_id,
            qr,
            msg,
            reply_markup=kb,
            force_protect=False,
        )
        if qr_sent is not None:
            qmid = _extract_msg_id(qr_sent)
            if qmid:
                context.user_data["protected_qr_msg_id"] = qmid
    except Exception as e:
        logger.error(f"QR send failed: {e}")
        _err = await send_msg(context.bot, q.message.chat_id, f"⚠️ QR Error: {e}")
        schedule_auto_delete(context, q.message.chat_id, _err)


async def verify_start(q, context, pid):
    await answer(q)
    plan = fetch_plan(pid)
    if plan is None:
        await reply_q(q, "❌ Plan not found")
        return
    context.user_data["verify_plan_id"] = pid
    context.user_data["verify_state"] = "awaiting_screenshot"
    try:
        await q.message.delete()
    except TelegramError:
        pass
    kb = InlineKeyboardMarkup([[btn("👑 BACK TO HOME", "menu:home", style=None)]])
    require_utr = (get_setting("require_utr", "1") or "1") == "1"
    if require_utr:
        prompt = (
            "📱 Send your payment screenshot now\n\n"
            "Make sure the transaction ID / UTR is clearly visible."
        )
    else:
        prompt = (
            "📱 Send your payment screenshot now\n\n"
            "Make sure the amount and receiver are clearly visible."
        )
    sent = await send_msg(
        context.bot, q.message.chat_id, prompt, reply_markup=kb
    )
    schedule_auto_delete(context, q.message.chat_id, sent)


async def _finalize_payment_submission(update, context, utr=""):
    msg = update.message
    pid = context.user_data.get("verify_plan_id")
    screenshot = context.user_data.get("verify_screenshot")
    plan = fetch_plan(pid) if pid else None

    if plan is None or not screenshot:
        for k in ("verify_state", "verify_plan_id", "verify_screenshot", "pay_plan_id", "pay_amount"):
            context.user_data.pop(k, None)
        await reply_msg(update, "❌ Plan no longer exists or screenshot missing")
        return

    existing = has_pending_payment(msg.from_user.id, pid)
    if existing:
        await reply_msg(update, f"⏳ Already pending #{existing['id']}")
        for k in ("verify_state", "verify_plan_id", "verify_screenshot", "pay_plan_id", "pay_amount"):
            context.user_data.pop(k, None)
        return

    if context.user_data.get("pay_plan_id") == pid and context.user_data.get("pay_amount") is not None:
        payable_amount = float(context.user_data["pay_amount"])
    else:
        payable_amount = float(plan["price"])

    payment_id = create_payment(
        user_id=msg.from_user.id,
        username=msg.from_user.username or "",
        plan_id=pid,
        plan_name=plan["name"],
        amount=payable_amount,
        validity=int(plan["validity_days"]),
        screenshot_file_id=screenshot,
        utr=utr,
    )

    for k in ("verify_state", "verify_plan_id", "verify_screenshot", "pay_plan_id", "pay_amount"):
        context.user_data.pop(k, None)

    utr_line = f"<code>{esc(utr)}</code>" if utr else "<i>not required</i>"
    caption = (
        "💳 NEW PAYMENT REQUEST\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💎 Plan: {esc(plan['name'])}\n"
        f"👤 User: {esc(safe_name(msg.from_user))}\n"
        f"🆔 ID: <code>{msg.from_user.id}</code>\n"
        f"💰 Amount: {format_inr(payable_amount)}\n"
        f"🧾 UTR: {utr_line}\n"
        f"🧾 Payment ID: #{payment_id}"
    )
    kb = InlineKeyboardMarkup([
        [
            btn("✅ Approve", f"admin:pay:approve:{payment_id}", style="success"),
            btn("❌ Reject", f"admin:pay:reject:{payment_id}", style="danger"),
        ]
    ])
    for admin_id in current_admin_ids():
        try:
            await send_photo_msg(
                context.bot, admin_id, screenshot, caption, reply_markup=kb
            )
        except TelegramError as e:
            logger.warning(f"admin notify {admin_id} failed: {e}")

    await reply_msg(update, "✅ Payment submitted!\n\n⏳ Waiting for admin approval...")


async def verify_handle_message(update, context):
    state = context.user_data.get("verify_state")
    if not state:
        return False
    msg = update.message

    if state == "awaiting_screenshot":
        if not msg.photo:
            await reply_msg(update, "❌ Please send a payment screenshot (photo)")
            return True
        context.user_data["verify_screenshot"] = msg.photo[-1].file_id
        require_utr = (get_setting("require_utr", "1") or "1") == "1"
        if not require_utr:
            try:
                await _finalize_payment_submission(update, context, utr="")
            except Exception as e:
                logger.exception(f"submit without utr failed: {e}")
                await reply_msg(update, "❌ Something went wrong. Please try again.")
            return True
        context.user_data["verify_state"] = "awaiting_utr"
        await reply_msg(
            update,
            "✅ Payment screenshot received!\n"
            "━━━━━━━━━━━━━━━\n"
            "🧾 Final Step — Send your UTR / Transaction ID\n\n"
            "• Open transaction details in your UPI app (GPay / PhonePe / Paytm) and paste the UTR / Reference ID below.\n\n"
            "⚠️ Order will be sent to admin after UTR.",
        )
        return True

    if state == "awaiting_utr":
        utr = (msg.text or "").strip()
        if len(utr) < 4:
            await reply_msg(update, "❌ Invalid UTR. Try again")
            return True
        await _finalize_payment_submission(update, context, utr=utr)
        return True

    return False


async def handle_user_callback(q, context, data):
    if data == "fsub:check":
        joined = await check_fsub_membership(context.bot, q.from_user.id, strict=True)
        if not joined:
            await answer(q, "❌ Please join the channel first!", True)
            return True
        await answer(q, "✅ Verified!")
        try:
            await q.message.delete()
        except TelegramError:
            pass
        await send_start_screen(
            context.bot, q.message.chat_id, context=context, skip_fsub=True
        )
        return True

    if await enforce_strict_fsub(context.bot, q.message.chat_id, q.from_user.id):
        await answer(q, "🔒 Join channel first!", True)
        return True

    if data == "menu:home":
        await menu_home(q, context)
        return True
    if data == "menu:howtobuy":
        await menu_howtobuy(q, context)
        return True
    if data == "menu:support":
        await menu_support(q, context)
        return True
    if data == "menu:support:contact":
        await menu_support_contact(q, context)
        return True
    if data == "menu:proof":
        await menu_proof(q, context)
        return True
    if data == "menu:mycourses":
        await answer(q)
        await _send_my_courses(context.bot, q.message.chat_id, q.from_user.id)
        return True
    if data.startswith("plan:view:"):
        await plan_view(q, context, int(data.rsplit(":", 1)[1]))
        return True
    if data.startswith("plan:fsub_verify:"):
        await plan_fsub_verify(q, context, int(data.rsplit(":", 1)[1]))
        return True
    if data.startswith("plan:pay:"):
        await plan_pay(q, context, int(data.rsplit(":", 1)[1]))
        return True
    if data.startswith("plan:verify:"):
        await verify_start(q, context, int(data.rsplit(":", 1)[1]))
        return True
    if data.startswith("user:materials:"):
        pid = int(data.rsplit(":", 1)[1])
        uid = q.from_user.id
        allowed = (uid in current_admin_ids()) or has_approved_payment(uid, pid)
        if not allowed:
            await answer(
                q, "⛔ Purchase this plan first to access Videos & PDFs.", True
            )
            return True
        mats = fetch_plan_materials(pid)
        if not mats:
            await answer(q, "😕 No videos/PDFs uploaded for this plan yet.", True)
            return True
        await answer(q, f"📤 Sending {len(mats)} files...")
        protect = get_setting("protect_content", "0") == "1"
        await send_plan_materials(context.bot, q.message.chat_id, pid, protect=protect)
        return True

    return False